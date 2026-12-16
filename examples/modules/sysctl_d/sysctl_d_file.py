# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a whole sysctl.d drop-in with ``sysctl_d.file``.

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
Alpine -- and flag ``sudo=True`` because spooling, installing and reloading
need root.

``settings`` is a tuple of pairs, not a dict, because ``op()`` arguments must be
hashable. The operation compares parsed assignments: comments and order alone
do not cause a rewrite, while extra or stale assignments do. A changed write
spools text through an unprivileged transfer, installs it root-owned with the
requested ``mode`` (``0640`` here) and applies only that file with ``sysctl -p``.
``apply=False`` defers runtime changes; ``present=False`` removes the file and
runs the whole-system reload. The example passes ``busybox=False`` on the
removals to select the procps ``sysctl --system`` rendering explicitly, skipping
the backend probe; supported Ubuntu and RedHat hosts all ship procps/procps-ng.
That whole-system reload is strict: a broken drop-in elsewhere on the host makes
it fail and raise.

Each request is yielded twice: prepare plans both as changes, while apply
performs the first and reports the second as unchanged with a fresh fact cache --
the writes converge, the first removal deletes the drop-in and reloads the
system, and the second removal reports it already absent.

The script snapshots each supported host's existing drop-in (content and
metadata) and live values for the managed keys before deploying. The example is
self-restoring: a cleanup deploy in ``finally`` restores a pre-existing drop-in
byte for byte with its captured mode and owner, or removes the example drop-in
with ``present=False, apply=False`` when it was absent before, restores the
captured live kernel values with runtime-only ``sysctl -w`` writes, even after
a failed apply, so the shared host is left as found; ``--check`` never runs it.
The offline pytest suite injects ``SimulatedHost`` and never connects.

**This changes root-owned configuration and live kernel settings. Use throwaway
hosts and review the plan before applying.**

Run it with::

    uv run python examples/modules/sysctl_d/sysctl_d_file.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    File,
    FileContents,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    SysctlEffective,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    sysctl,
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

PATH = "/etc/sysctl.d/50-network.conf"
MODE = "0640"
SETTINGS = (("vm.swappiness", 10), ("net.ipv4.ip_forward", 1))
SETTING_KEYS = tuple(key for key, _ in SETTINGS)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same skip decision. These are the families ``provision_sysctl_d.py``
    supports; Alpine is skipped.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Write the file twice, then remove it twice to demonstrate idempotence."""
    yield op(
        sysctl_d.file,
        name="Install drop-in",
        path=PATH,
        settings=SETTINGS,
        mode=MODE,
        sudo=True,
        when=is_supported,
    )
    yield op(
        sysctl_d.file,
        name="Verify drop-in",
        path=PATH,
        settings=SETTINGS,
        mode=MODE,
        sudo=True,
        when=is_supported,
    )
    yield op(
        sysctl_d.file,
        name="Remove drop-in",
        path=PATH,
        present=False,
        apply=True,
        busybox=False,
        sudo=True,
        when=is_supported,
    )
    yield op(
        sysctl_d.file,
        name="Verify drop-in removal",
        path=PATH,
        present=False,
        apply=True,
        busybox=False,
        sudo=True,
        when=is_supported,
    )


async def _snapshot_original(
    hosts: list[Host],
) -> dict[
    str,
    tuple[
        tuple[str, str, str, str] | None,
        tuple[tuple[str, str], ...],
    ],
]:
    """Read each host's drop-in metadata and live managed kernel values."""
    contents = await gather_fact(hosts, FileContents, PATH)
    stats = await gather_fact(hosts, File, PATH)
    effective = await gather_fact(hosts, SysctlEffective)
    snapshot: dict[
        str,
        tuple[
            tuple[str, str, str, str] | None,
            tuple[tuple[str, str], ...],
        ],
    ] = {}
    for host in hosts:
        content = contents.get(host.name)
        file_state: tuple[str, str, str, str] | None = None
        if content is not None:
            meta = stats.get(host.name)
            if isinstance(meta, dict):
                file_state = (
                    content,
                    str(meta["mode"]),
                    str(meta["user"]),
                    str(meta["group"]),
                )
            else:
                file_state = (content, "644", "root", "root")
        live = effective.get(host.name) or {}
        runtime: list[tuple[str, str]] = []
        for key in SETTING_KEYS:
            if key in live:
                runtime.append((key, str(live[key])))
        snapshot[host.name] = (file_state, tuple(runtime))
    return snapshot


def build_cleanup(
    original: dict[
        str,
        tuple[
            tuple[str, str, str, str] | None,
            tuple[tuple[str, str], ...],
        ],
    ],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the frozen pre-deployment snapshot.

    A pre-existing drop-in is restored byte for byte with its captured mode and
    owner; a file the example created is removed with ``apply=False`` so no
    strict whole-system reload runs. Captured live kernel values are restored
    with runtime-only ``sysctl -w`` writes after the file is back in place.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        file_state, runtime_state = state
        if file_state is None:
            yield op(
                sysctl_d.file,
                name="Remove the example drop-in",
                path=PATH,
                present=False,
                apply=False,
                sudo=True,
                when=is_supported,
            )
        else:
            content, mode, user, group = file_state
            yield op(
                files.install,
                name="Restore the pre-existing drop-in",
                content=content,
                dest=PATH,
                mode=mode,
                user=user,
                group=group,
                sudo=True,
                when=is_supported,
            )
        for key, value in runtime_state:
            yield op(
                sysctl.setting,
                name=f"Restore runtime {key}",
                key=key,
                value=value,
                persist=False,
                reload=False,
                sudo=True,
                when=is_supported,
            )

    return cleanup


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
        snapshot = await _snapshot_original(hosts)
        cleanup_deploy = build_cleanup(snapshot)

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo the example drop-in and runtime values whatever happened
            # above -- the shared host must come back as the sweep found it. A
            # cleanup failure must not replace the apply error: print it and
            # exit non-zero only when the apply succeeded.
            print("\n== Cleaning up the example drop-in ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup_deploy)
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
