# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, update and remove flatpak applications with ``flatpak.latest``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory``
   (e.g. ``inventory.json``) -- a list of dictionaries, each holding a host's
   name plus its SSH ``connection`` information -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError``
   naming the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers facts
and runs commands for real, and ``run`` closes those connections when it
finishes. The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

``flatpak.latest`` is the dedicated-operation spelling of
``flatpak.packages(..., latest=True)``: missing applications are installed from
``remote`` (or Flatpak's configured remotes), while installed applications are
updated only when the ``FlatpakUpdates`` fact reports a pending update, so a
converged installation plans no change instead of running an unconditional
upgrade. The script exercises both spellings: it yields ``flatpak.latest``
twice for ``org.videolan.VLC`` (the first installs the application, the second
is a no-op through the fresh per-step fact cache), then yields
``flatpak.packages`` with ``latest=True`` for the same already-installed
application (a no-op update check gated by ``FlatpakUpdates``), then removes
the application again twice -- the first removal uninstalls it and the second
is a no-op. Installing, updating and removing system applications write
root-owned state, so every request is flagged ``sudo=True`` and the driver
elevates its commands; the fact reads stay unprivileged.

The example is *self-restoring*: the deploy removes the application at the
end, and a cleanup deploy in a ``finally`` repeats that removal as a safety
net if the main deploy fails partway, so the shared hosts end as they were
found. A cleanup failure does not mask a main failure and exits non-zero after
a successful run. ``--check`` stops after the dry plan without changing any
host or running cleanup.

Every request carries ``when=is_ubuntu_or_redhat``: the Ubuntu and RedHat demo
hosts are the ones ``provision_flatpak.py`` provisions with flatpak, and on a
host outside those two families the driver skips each request without
materializing it -- neither the ``flatpak`` commands nor the ``FlatpakPackages``
and ``FlatpakUpdates`` facts behind them run -- so plan and log render
``[skipped: when guard is_ubuntu_or_redhat]``. The shared inventory holds
three hosts in the ``"Ubuntu"`` family and two in the ``"RedHat"`` family
alongside two in ``"Alpine"``, so each run deploys on the five flatpak hosts
and skips the Alpine ones.

The example assumes the module's supporting software is already provisioned
with ``provision_flatpak.py --inventory inventory.json --present True``; it
does not provision flatpak itself and only imports utility functions from the
helper. That standalone step installs the ``flatpak`` package with
``apt.packages`` on Ubuntu and ``dnf.packages`` on the RedHat hosts and adds
the ``flathub`` remote the install resolves ``org.videolan.VLC`` against.
Without it the ``FlatpakPackages`` fact read would silently read as ``[]`` (its
``2>/dev/null || true`` guard swallows the missing command) and the elevated
``sudo flatpak install`` would fail with ``command not found``; without the
remote the install could not resolve the application ID.

Run it with::

    uv run python examples/modules/flatpak/flatpak_latest.py --inventory inventory.json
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
    flatpak,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The flatpak provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_flatpak`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_flatpak import SUPPORTED_FAMILIES, inventory_parser

# The application to install, check for updates and remove again -- the
# baseline's own documented example application. A module-level tuple, so the
# request kwargs stay hashable and identical in the prepare and apply phases.
APPLICATIONS = ("org.videolan.VLC",)

# The remote to install from: flathub, the application repository the baseline's
# flatpak documentation uses. Ignored by update and removal requests.
REMOTE = "flathub"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function so both deploy phases reach the same eligibility
    decision. The Ubuntu and RedHat demo hosts are the ones
    ``provision_flatpak.py`` provisions with flatpak, so every request is
    guarded to those two families; on the Alpine hosts outside them the driver
    skips the requests without materializing them.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install/update with ``flatpak.latest``, check ``latest=True``, then remove.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError).
    Eligibility is expressed with the ``when=is_ubuntu_or_redhat`` guard each
    request carries, not with an ``if``, so every host keeps the identical
    five-request schedule. The first two requests call ``flatpak.latest``: the
    first installs ``org.videolan.VLC`` from ``flathub`` because it is absent,
    and the second is a no-op in the apply phase against the fresh per-step
    fact cache. The third calls ``flatpak.packages(..., latest=True)`` for the
    now-installed application, so it reads ``FlatpakUpdates`` and plans no
    update when none is pending. The last two remove the application again and
    repeat the removal as a no-op, leaving the host's flatpak state as found.

    Installing, updating and removing system applications write root-owned
    state, so all five requests are flagged ``sudo=True`` and the driver
    elevates their commands; only the fact reads stay unprivileged.
    """
    yield op(
        flatpak.latest,
        name="Install or update VLC from flathub (flatpak.latest)",
        packages=APPLICATIONS,
        remote=REMOTE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        flatpak.latest,
        name="Re-run flatpak.latest (no-op)",
        packages=APPLICATIONS,
        remote=REMOTE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        flatpak.packages,
        name="Check VLC is current (packages latest=True)",
        packages=APPLICATIONS,
        remote=REMOTE,
        latest=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        flatpak.packages,
        name="Remove VLC again",
        packages=APPLICATIONS,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        flatpak.packages,
        name="Re-run removal (no-op)",
        packages=APPLICATIONS,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example application again as a safety net.

    The deploy already removes the application at the end; repeating the
    removal in a ``finally`` guarantees a partial deploy leaves nothing behind.
    The request is idempotent on an absent application, so a converged host
    plans no change, and it stays guarded to the supported families.
    """
    yield op(
        flatpak.packages,
        name="Remove the example application (cleanup)",
        packages=APPLICATIONS,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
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
        # flatpak list and remote-ls reads are read-only) so the plan reflects
        # each host's real pre-deployment state; no command that mutates a host
        # is sent. A request the ``when`` guard rejects is planned as
        # [skipped: when guard is_ubuntu_or_redhat] without materializing it,
        # so neither fact is read on that host either.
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
            # Remove the example application whatever happened above. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
