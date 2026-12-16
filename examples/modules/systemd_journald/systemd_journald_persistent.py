# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable persistent journal storage with ``systemd_journald.persistent``.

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

**Host prerequisite.** systemd-journald ships in the baseline ``systemd``
package on Ubuntu and RedHat, so there is no supporting software to install:
the standalone ``provision_systemd_journald.py --inventory inventory.json
--present True`` is an explicit no-op. This example does not provision it.
Each request carries ``when=is_supported`` -- the guard admits only the Ubuntu
and RedHat families ``SUPPORTED_FAMILIES`` lists and skips other hosts, such as
the OpenRC Alpine host, which has no systemd-journald.

The operation reconciles ``/var/log/journal`` to ``root:systemd-journal`` mode
``2755``, manages a dedicated ``Storage=persistent`` drop-in, restarts journald
when that configuration changes, and flushes runtime logs into persistent storage.
A repeated request is a no-op once the dedicated drop-in, directory metadata and
effective storage setting are correct. A later drop-in that overrides the managed
`Storage=` value raises `ValueError` so the conflict is visible rather than silent.

This changes system logging state and removes no existing files when enabled.
To disable persistence and remove the persistent directory, see
``systemd_journald_persistent_disable.py``; that path is irreversible.
Flag the request ``sudo=True`` because the directory, drop-in and service mutation
all require root.

The script snapshots each supported host's dedicated
``99-reemote-persistent.conf``, whether ``/etc/systemd/journald.conf.d`` existed,
the ``/var/log/journal`` directory, and whether ``systemd-journald`` was running
before deploying. A non-regular or unreadable managed path, or a service state
other than ``active``/``inactive``, fails the snapshot instead of being treated
as absent or not running. The example is self-restoring: a cleanup deploy in
``finally`` restores a pre-existing drop-in's content and metadata or removes
the example drop-in, stops journald when the restored configuration or directory
actually changed, then restores or removes ``/var/log/journal`` (only removing
it when it was absent before, so pre-existing journals are never deleted),
removes the drop-in directory when the example created it, and finally restores
journald's original running state so the restored configuration loads after the
directory is back in place -- even after a failed apply, so the shared host is
left as found; ``--check`` never runs it. The offline pytest suite imports the
script and builds its request but never connects.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_persistent.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Collection, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Directory,
    File,
    FileContents,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    SystemdServiceState,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    systemd,
    systemd_journald,
    validate_inventory,
)

# The systemd_journald provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_systemd_journald`` resolves
# whether the example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd_journald import SUPPORTED_FAMILIES, inventory_parser

PERSISTENT_DIR = "/var/log/journal"
DROPIN_DIR = "/etc/systemd/journald.conf.d"
PERSISTENT_DROPIN_NAME = "99-reemote-persistent.conf"
PERSISTENT_DROPIN_PATH = f"{DROPIN_DIR}/{PERSISTENT_DROPIN_NAME}"
PERSISTENT_DROPIN_CONTENT = "[Journal]\nStorage=persistent\n"
MANAGED_DIRECTORY = ("2755", "root", "systemd-journal")
SERVICE_NAME = "systemd-journald"

# Only states whose running half is unambiguous may be snapshotted; anything else
# (None when systemctl cannot be read, failed, activating, ...) fails the
# snapshot closed rather than guessing "not running".
SNAPSHOT_SERVICE_STATES = ("active", "inactive")

# Per-host pre-deployment state: (drop-in content/mode/owner tuple or None when
# absent, True when the drop-in directory existed, /var/log/journal mode/owner
# tuple or None when absent, True when journald was active).
DirectoryState = tuple[str, str, str] | None
PersistentSnapshot = tuple[
    tuple[str, str, str, str] | None,
    bool,
    DirectoryState,
    bool,
]


class SnapshotError(RuntimeError):
    """Raised when a managed path cannot be snapshotted safely."""


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same skip decision. These are the families ``provision_systemd_journald.py``
    supports; the OpenRC Alpine host has no systemd-journald, so the driver
    skips the request.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable persistent storage twice to show convergence."""
    yield op(
        systemd_journald.persistent,
        name="Enable persistent journal storage",
        enabled=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd_journald.persistent,
        name="Re-enable persistent journal storage (no-op)",
        enabled=True,
        sudo=True,
        when=is_supported,
    )


async def _snapshot_dropins(
    hosts: list[Host],
) -> dict[str, tuple[str, str, str, str] | None]:
    """Read each host's existing persistent drop-in, rejecting unsafe paths."""
    contents = await gather_fact(hosts, FileContents, PERSISTENT_DROPIN_PATH)
    stats = await gather_fact(hosts, File, PERSISTENT_DROPIN_PATH)
    snapshot: dict[str, tuple[str, str, str, str] | None] = {}
    for host in hosts:
        meta = stats.get(host.name)
        content = contents.get(host.name)
        if meta is None:
            if content is not None:
                raise SnapshotError(
                    f"{host.name}: {PERSISTENT_DROPIN_PATH} has content "
                    "but no stat metadata"
                )
            snapshot[host.name] = None
            continue
        if meta is False:
            raise SnapshotError(
                f"{host.name}: {PERSISTENT_DROPIN_PATH} exists but is not "
                "a regular file"
            )
        if not isinstance(meta, dict):
            raise SnapshotError(
                f"{host.name}: unexpected {PERSISTENT_DROPIN_PATH} metadata: "
                f"{meta!r}"
            )
        if content is None:
            raise SnapshotError(
                f"{host.name}: cannot read existing {PERSISTENT_DROPIN_PATH}; "
                "refusing to treat it as absent"
            )
        snapshot[host.name] = (
            content,
            str(meta["mode"]),
            str(meta["user"]),
            str(meta["group"]),
        )
    return snapshot


async def _snapshot_dropin_dirs(hosts: list[Host]) -> dict[str, bool]:
    """Read whether each host already had ``/etc/systemd/journald.conf.d``."""
    directories = await gather_fact(hosts, Directory, DROPIN_DIR)
    snapshot: dict[str, bool] = {}
    for host in hosts:
        meta = directories.get(host.name)
        if meta is None:
            snapshot[host.name] = False
        elif meta is False:
            raise SnapshotError(
                f"{host.name}: {DROPIN_DIR} exists but is not a directory"
            )
        elif isinstance(meta, dict):
            snapshot[host.name] = True
        else:
            raise SnapshotError(
                f"{host.name}: unexpected {DROPIN_DIR} metadata: {meta!r}"
            )
    return snapshot


async def _snapshot_original(
    hosts: list[Host],
) -> dict[str, PersistentSnapshot]:
    """Snapshot drop-in, parent directory, /var/log/journal and service state."""
    dropins = await _snapshot_dropins(hosts)
    dropin_dirs = await _snapshot_dropin_dirs(hosts)
    directories = await gather_fact(hosts, Directory, PERSISTENT_DIR)
    states = await gather_fact(hosts, SystemdServiceState, SERVICE_NAME)
    snapshot: dict[str, PersistentSnapshot] = {}
    for host in hosts:
        meta = directories.get(host.name)
        if meta is None:
            directory: DirectoryState = None
        elif meta is False:
            raise SnapshotError(
                f"{host.name}: {PERSISTENT_DIR} exists but is not a directory"
            )
        elif isinstance(meta, dict):
            directory = (
                str(meta["mode"]),
                str(meta["user"]),
                str(meta["group"]),
            )
        else:
            raise SnapshotError(
                f"{host.name}: unexpected {PERSISTENT_DIR} metadata: {meta!r}"
            )
        state = states.get(host.name)
        if state not in SNAPSHOT_SERVICE_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} running state: "
                f"{state!r}"
            )
        snapshot[host.name] = (
            dropins[host.name],
            dropin_dirs[host.name],
            directory,
            state == "active",
        )
    return snapshot


async def _changed_state(
    hosts: list[Host],
    original: dict[str, PersistentSnapshot],
) -> tuple[frozenset[str], frozenset[str]]:
    """Read the drop-in and directory back after apply.

    Returns the hosts whose drop-in content and ``/var/log/journal`` metadata
    actually differ from the snapshot, so cleanup only bounces journald for
    real changes. Missing or unreadable values count as changed so cleanup still
    restores and reloads conservatively.
    """
    contents = await gather_fact(hosts, FileContents, PERSISTENT_DROPIN_PATH)
    stats = await gather_fact(hosts, File, PERSISTENT_DROPIN_PATH)
    directories = await gather_fact(hosts, Directory, PERSISTENT_DIR)
    config_changed: set[str] = set()
    directory_changed: set[str] = set()
    for host in hosts:
        state = original.get(host.name)
        if state is None:
            continue
        dropin, _dropin_dir_present, directory, _was_running = state
        content = contents.get(host.name)
        meta = stats.get(host.name)
        if dropin is None:
            if content is not None or meta is not None:
                config_changed.add(host.name)
        elif (
            dropin[0] != PERSISTENT_DROPIN_CONTENT
            and content != dropin[0]
        ):
            config_changed.add(host.name)
        current_dir = directories.get(host.name)
        if directory is None:
            if current_dir is not None:
                directory_changed.add(host.name)
        elif directory != MANAGED_DIRECTORY:
            if not isinstance(current_dir, dict):
                directory_changed.add(host.name)
            else:
                current = (
                    str(current_dir["mode"]),
                    str(current_dir["user"]),
                    str(current_dir["group"]),
                )
                if current != directory:
                    directory_changed.add(host.name)
    return frozenset(config_changed), frozenset(directory_changed)


def build_cleanup(
    original: dict[str, PersistentSnapshot],
    config_changed: Collection[str] | None = None,
    directory_changed: Collection[str] | None = None,
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the frozen pre-deployment snapshot.

    The dedicated drop-in is restored or removed first. When that restoration
    (or ``/var/log/journal`` restoration) reflects an actual post-apply change,
    journald is stopped before ``/var/log/journal`` is restored or removed (only
    removed when it was absent before, so pre-existing journals survive), then a
    drop-in directory the example created is removed, and finally journald is
    started or left stopped to match its captured running state so the restored
    configuration is loaded after the directory is back in place. A host is
    treated as actually changed when named in ``config_changed`` or
    ``directory_changed``; a ``None`` collection conservatively treats every
    host whose snapshot needs that restoration as changed.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        dropin, dropin_dir_present, directory, was_running = state

        restores_config = False
        if dropin is None:
            restores_config = True
            yield op(
                systemd_journald.config,
                name="Remove the example persistent drop-in",
                dropin_name=PERSISTENT_DROPIN_NAME,
                present=False,
                restarted=False,
                sudo=True,
                when=is_supported,
            )
        elif dropin[0] != PERSISTENT_DROPIN_CONTENT:
            restores_config = True
            content, mode, user, group = dropin
            yield op(
                files.install,
                name="Restore the pre-existing persistent drop-in",
                content=content,
                dest=PERSISTENT_DROPIN_PATH,
                mode=mode,
                user=user,
                group=group,
                sudo=True,
                when=is_supported,
            )

        restores_directory = directory is None or directory != MANAGED_DIRECTORY
        needs_stop = (
            restores_config
            and (config_changed is None or host.name in config_changed)
        ) or (
            restores_directory
            and (directory_changed is None or host.name in directory_changed)
        )
        if needs_stop:
            # Stop before touching /var/log/journal: a running journald would
            # still have the example's config loaded and could resolve its
            # storage against the directory while it is removed or restored.
            yield op(
                systemd.service,
                name="Stop journald before restoring persistent storage",
                service=SERVICE_NAME,
                running=False,
                restarted=False,
                sudo=True,
                when=is_supported,
            )

        if directory is None:
            yield op(
                files.directory,
                name="Remove /var/log/journal created by the example",
                path=PERSISTENT_DIR,
                present=False,
                sudo=True,
                when=is_supported,
            )
        elif directory != MANAGED_DIRECTORY:
            mode, user, group = directory
            yield op(
                files.directory,
                name="Restore pre-existing /var/log/journal metadata",
                path=PERSISTENT_DIR,
                present=True,
                user=user,
                group=group,
                mode=mode,
                sudo=True,
                when=is_supported,
            )

        if not dropin_dir_present:
            yield op(
                files.directory,
                name="Remove the journald drop-in directory created by the example",
                path=DROPIN_DIR,
                present=False,
                sudo=True,
                when=is_supported,
            )

        yield op(
            systemd.service,
            name="Restore the journald service state",
            service=SERVICE_NAME,
            running=was_running,
            restarted=False,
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
            # Undo the example persistent storage whatever happened above --
            # the shared host must come back as the sweep found it. A cleanup
            # failure must not replace the apply error: print it and exit
            # non-zero only when the apply succeeded.
            print("\n== Cleaning up the example persistent storage ==")
            config_changed: frozenset[str] | None
            directory_changed: frozenset[str] | None
            try:
                config_changed, directory_changed = await _changed_state(
                    hosts, snapshot
                )
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(
                    "\nWARNING: could not re-read the journald configuration "
                    f"or {PERSISTENT_DIR}: {exc}; "
                    "treating every restored path as changed",
                    file=sys.stderr,
                )
                config_changed = None
                directory_changed = None
            cleanup_deploy = build_cleanup(
                snapshot, config_changed, directory_changed
            )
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
    except (CommandError, HostConnectionError, PrivilegeError, SnapshotError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command; SnapshotError reports
        # an unsafe or unreadable managed path. Print it and exit non-zero --
        # no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
