# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove flatpak applications with ``flatpak install``/``uninstall``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory``
   (e.g. ``inventory.json``) -- an inventory is just a list of dictionaries,
   each holding a host's name plus its SSH ``connection`` information (address,
   username and client key), which is exactly what JSON expresses -- and
   validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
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

``flatpak.packages`` is reemote's port of the baseline's ``flatpak.packages``:
it installs (or with ``present=False`` removes) flatpak applications by their
reverse-domain IDs, optionally from a named ``remote``. The operation is
idempotent on the ``FlatpakPackages`` fact (``flatpak list --system --app
--columns=application``): a requested ID absent from the installed list is
queued for install, one present under ``present=False`` for removal, and
flatpak application IDs carry no version to compare, so a listed ID is
present. The script yields the *same* install request twice and the *same*
removal request twice to show that idempotence across the two phases: the
prepare phase plans both halves of each pair as changes (nothing is sent yet),
while the apply phase runs the first and reports the second as a no-op, because
the fresh per-step fact cache re-reads the listing against the updated state.
Installing and then removing the same application makes the example
*self-restoring* (as long as the application was not installed beforehand):
it leaves the host's flatpak state as it found it, which matters because the
shared hosts are swept by every example. A cleanup deploy
in a ``finally`` repeats the removal as a safety net if the main deploy fails
partway; a cleanup failure does not mask a main failure and exits non-zero
after a successful run.

Installing from a ``remote`` names the source flatpak resolves the application
ID against -- ``flathub`` here, the repository behind the baseline's own
documented example -- and the remote is applied to the install direction only,
as in the baseline: an uninstall needs no source because the application is
already resolved. The remote and every application ID are shell-quoted in the
rendered commands (``flatpak install --system --noninteractive flathub
org.videolan.VLC``, then ``flatpak uninstall --system --noninteractive
org.videolan.VLC``). The default ``method="system"`` addresses root-owned
state; ``method="user"`` renders ``--user`` instead and is available for
applications installed for the invoking login user. This example demonstrates
the default ``method="system"`` scope; the read-only fact examples in this
directory exercise ``method="user"``.

Installing and removing system packages write root-owned state, so the requests
are flagged ``sudo=True`` and the driver elevates their commands; the
``flatpak list`` fact read is unprivileged. Every request carries
``when=is_ubuntu_or_redhat``: the Ubuntu and RedHat demo hosts are the ones
``provision_flatpak.py`` provisions with flatpak, and on a host outside those
two families the driver skips each request without materializing it -- neither
the ``flatpak`` commands nor the ``FlatpakPackages`` fact behind them runs --
so plan and log render ``[skipped: when guard is_ubuntu_or_redhat]``. The
shared inventory holds three hosts in the ``"Ubuntu"`` family and two in the
``"RedHat"`` family alongside two in ``"Alpine"``, so each run installs and
removes on the five flatpak hosts and skips the Alpine ones.

flatpak is *not* set up out of the box on either demo family -- Ubuntu ships
snap, not flatpak, and the Enterprise Linux image ships neither -- so the
example assumes the module's supporting software is already provisioned with
``provision_flatpak.py --inventory inventory.json --present True``; it does not
provision flatpak itself and only imports utility functions from the helper.
That standalone step installs the ``flatpak`` package with ``apt.packages`` on
Ubuntu and ``dnf.packages`` on the RedHat hosts and adds the ``flathub`` remote
the install resolves ``org.videolan.VLC`` against. Without it the
``FlatpakPackages`` fact read would silently read as ``[]`` (its
``2>/dev/null || true`` guard swallows the missing command) and the elevated
``sudo flatpak install`` would fail with ``command not found``; without the
remote the install could not resolve the application ID.

The script covers the ``packages`` operation; the sibling ``flatpak_latest.py``
covers ``flatpak.latest`` and the ``latest=True`` update direction, and the
read-only fact scripts gather ``FlatpakPackage``, ``FlatpakPackages`` and
``FlatpakUpdates`` on their own.

Run it with::

    uv run python examples/modules/flatpak/flatpak_packages.py --inventory inventory.json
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

# The application to install and remove again -- the baseline's own documented
# example application. A module-level tuple, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
APPLICATIONS = ("org.videolan.VLC",)

# The remote to install from: flathub, the application repository the baseline's
# flatpak documentation uses. Ignored by the removal direction.
REMOTE = "flathub"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. The Ubuntu and RedHat demo hosts are the ones
    ``provision_flatpak.py`` provisions with flatpak before this example
    deploys (see the module docstring), so the install/removal is guarded to
    those two families; on the Alpine hosts outside them every request below
    would fail before doing anything, so the driver skips them all instead.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the application -- twice, to show idempotence -- then remove it.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    Eligibility is expressed with the ``when=is_ubuntu_or_redhat`` guard each
    request carries, not with an ``if``, so every host keeps the identical
    four-request schedule. The first request installs whatever IDs the
    ``FlatpakPackages`` listing does not carry yet; the second carries the same
    arguments and is a no-op in the apply phase once the first install listed
    them. The third removes the application again (``present=False``) and the
    fourth is its no-op repeat, leaving the host's flatpak state as found so
    the shared-host example sweep is not polluted.

    Installing and removing both write system state, so all four requests
    are flagged ``sudo=True`` and the driver elevates their commands over
    SSH; only the fact reads stay unprivileged.
    """
    yield op(
        flatpak.packages,
        name="Install VLC from flathub",
        packages=APPLICATIONS,
        remote=REMOTE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        flatpak.packages,
        name="Re-run install (no-op)",
        packages=APPLICATIONS,
        remote=REMOTE,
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
        # flatpak list read is read-only) so the plan reflects each host's
        # real pre-deployment state; no command that mutates a host is sent.
        # A request the ``when`` guard rejects is planned as
        # [skipped: when guard is_ubuntu_or_redhat] without materializing it,
        # so its fact is not read on that host either.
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
