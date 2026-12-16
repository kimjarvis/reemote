# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune unmanaged drop-ins with ``sysctl_d.prune``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by ``when=is_supported``.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

**Host prerequisite.** ``sysctl`` ships in the baseline ``procps`` or
``procps-ng`` package on Ubuntu and RedHat, so there is no supporting software
to install: the standalone ``provision_sysctl_d.py --inventory inventory.json
--present True`` is an explicit no-op. This example does not provision it.
Each request carries ``when=is_supported`` -- the guard admits only the Ubuntu
and RedHat families ``SUPPORTED_FAMILIES`` lists and skips other hosts, such as
Alpine -- and flag ``sudo=True`` because pruning touches root-owned files.

Pruning is destructive, so this example deliberately uses the dedicated
directory ``/etc/sysctl.d/reemote-example`` rather than the system drop-in
directory, and keeps one named file. ``keep`` contains absolute paths, matching
``SysctlDropInFiles``. Only direct ``*.conf`` children are candidates. The
example bootstraps the directory with a kept drop-in and a stale drop-in before
pruning with the default ``apply=True``, so removing the stale drop-in triggers
the whole-system reload. The example drop-ins sit in a subdirectory outside the
direct ``*.conf`` walk, but ``sysctl --system`` still applies the host's own
configuration in precedence order; that reload is stateless and strict -- a
broken drop-in elsewhere on the host fails the command and raises, and host
settings outside the example directory may be reapplied. A second identical
prune proves convergence: apply removes the stale drop-in and reloads once,
then the repeat reports no unmanaged files and yields nothing (prepare plans
both against the pre-prune state). ``--check`` probes the bootstrap with a dry
plan and reports when the example drop-ins are absent, never creating or
removing anything.

The example is self-restoring as far as its own artifacts go: a cleanup deploy
in ``finally`` removes the example directory it created (``files.directory
present=False``) even after a failed apply, so the shared host is left as found;
the cleanup cannot undo unrelated live settings that the stateless whole-system
reload reapplied. ``--check`` never runs it. The offline pytest suite injects
``SimulatedHost`` and never opens a network connection.

**Review the plan carefully: every drop-in outside the allowlist is removed.
Use dedicated hosts before trying this yourself.**

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_prune.py --inventory inventory.json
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
    files,
    format_log,
    format_plan,
    op,
    run,
    sysctl_d,
    validate_inventory,
)

# The sysctl_d provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_sysctl_d`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_sysctl_d import SUPPORTED_FAMILIES, inventory_parser

DIRECTORY = "/etc/sysctl.d/reemote-example"
KEEP_FILE = DIRECTORY + "/10-keep.conf"
STALE_FILE = DIRECTORY + "/90-stale.conf"
KEEP = (KEEP_FILE,)
KEEP_SETTINGS = (("vm.swappiness", 10),)
STALE_SETTINGS = (("net.ipv4.ip_forward", 1),)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same skip decision. These are the families ``provision_sysctl_d.py``
    supports; Alpine is skipped.
    """
    return host.family in SUPPORTED_FAMILIES


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Stage the kept and stale drop-ins the prune demo compares."""
    yield op(
        sysctl_d.file,
        name="Stage the kept drop-in",
        path=KEEP_FILE,
        settings=KEEP_SETTINGS,
        apply=False,
        dir_path=DIRECTORY,
        sudo=True,
        when=is_supported,
    )
    yield op(
        sysctl_d.file,
        name="Stage the stale drop-in",
        path=STALE_FILE,
        settings=STALE_SETTINGS,
        apply=False,
        dir_path=DIRECTORY,
        sudo=True,
        when=is_supported,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Prune only the example-owned directory, then prove convergence."""
    yield op(
        sysctl_d.prune,
        name="Prune example drop-ins",
        keep=KEEP,
        path=DIRECTORY,
        apply=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        sysctl_d.prune,
        name="Verify example drop-ins pruned",
        keep=KEEP,
        path=DIRECTORY,
        apply=True,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example directory and everything inside it again."""
    yield op(
        files.directory,
        name="Remove the example directory",
        path=DIRECTORY,
        present=False,
        sudo=True,
        when=is_supported,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )

        if args.check:
            # Read-only preview: probe the bootstrap with a dry plan, never
            # create or remove the example directory in check mode.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _ = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample drop-ins are absent on "
                    + ", ".join(missing)
                    + "; skipping the prune plan (run without --check to stage them)."
                )
                return

            plans, _, _ = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            print("\n== Bootstrapping the example drop-ins ==")
            _, bootstrap_report, _ = await run(inventory, bootstrap)
            assert bootstrap_report is not None
            print(format_log(bootstrap_report))

            plans, _, _ = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo the example directory whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure must
            # not replace the apply error: print it and exit non-zero only when
            # the apply succeeded.
            print("\n== Cleaning up the example directory ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
