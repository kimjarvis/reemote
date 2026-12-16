# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a journald drop-in with ``systemd_journald.config``.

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

The deploy yields the same default drop-in request twice, then writes a second
drop-in under a custom ``dropin_name`` with ``restarted=False``. Prepare plans
all three requests from the pre-deployment state; apply writes and restarts
journald on the first request, reports the second as a no-op after reading the
installed file back, and installs the custom-named drop-in without restarting
journald.

``settings`` is a tuple of ``(key, value)`` pairs because operation arguments must
be hashable. The operation replaces the complete drop-in, so settings omitted from
the tuple are removed rather than preserved. Writes use an unprivileged spool
transfer followed by an elevated install, and the request is flagged ``sudo=True``.

The script snapshots each supported host's existing ``99-reemote.conf`` and
``98-reemote-no-restart.conf`` (content and metadata), whether
``/etc/systemd/journald.conf.d`` existed, and whether ``systemd-journald`` was
running before deploying. A non-regular path, an existing drop-in that cannot be
read, or a service state other than ``active``/``inactive`` fails the snapshot
instead of being treated as absent or not running. The example is self-restoring:
a cleanup deploy in ``finally`` restores each file's captured content and
metadata or removes each example-created drop-in when it did not exist before,
removes the drop-in directory when the example created it, and restores the
service's original running state (restarting journald only when a drop-in
actually differs from the snapshot and journald was running), even after a
failed apply, so the shared host is left as found; ``--check`` never runs it.
The offline pytest suite imports the script and builds its requests but never
connects.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_config.py --inventory inventory.json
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

SETTINGS = (
    ("SystemMaxUse", "1G"),
    ("MaxRetentionSec", "30day"),
    ("Compress", True),
    ("ForwardToSyslog", False),
)
EXTRA_SETTINGS = (("SyncIntervalSec", "5m"),)

DROPIN_NAME = "99-reemote.conf"
EXTRA_DROPIN_NAME = "98-reemote-no-restart.conf"
DROPIN_DIR = "/etc/systemd/journald.conf.d"
DROPIN_PATH = f"{DROPIN_DIR}/{DROPIN_NAME}"
EXTRA_DROPIN_PATH = f"{DROPIN_DIR}/{EXTRA_DROPIN_NAME}"
SERVICE_NAME = "systemd-journald"

# Only states whose running half is unambiguous may be snapshotted; anything else
# (None when systemctl cannot be read, failed, activating, ...) fails the
# snapshot closed rather than guessing "not running".
SNAPSHOT_SERVICE_STATES = ("active", "inactive")


def _render_dropin(settings: tuple[tuple[str, str | int | bool], ...]) -> str:
    """Render the complete drop-in ``systemd_journald.config`` will install."""
    values: dict[str, str] = {}
    for key, value in settings:
        if isinstance(value, bool):
            values[key] = "yes" if value else "no"
        else:
            values[key] = str(value)
    return "[Journal]\n" + "".join(f"{key}={values[key]}\n" for key in sorted(values))


DESIRED_CONTENT = _render_dropin(SETTINGS)
EXTRA_DESIRED_CONTENT = _render_dropin(EXTRA_SETTINGS)

ManagedDropinState = tuple[str, str, str, str] | None

# Ordered (drop-in name, path, rendered desired content) for every file the
# example writes and must restore.
MANAGED_DROPINS = (
    (DROPIN_NAME, DROPIN_PATH, DESIRED_CONTENT),
    (EXTRA_DROPIN_NAME, EXTRA_DROPIN_PATH, EXTRA_DESIRED_CONTENT),
)

# Per-host pre-deployment state: one drop-in content/mode/owner tuple or None per
# managed drop-in, True when the drop-in directory existed, True when journald was
# active.
ConfigSnapshot = tuple[
    tuple[ManagedDropinState, ...],
    bool,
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
    """Write the default drop-in twice, then a custom no-restart drop-in."""
    yield op(
        systemd_journald.config,
        name="Configure journald retention and compression",
        settings=SETTINGS,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd_journald.config,
        name="Reconfigure journald (no-op)",
        settings=SETTINGS,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd_journald.config,
        name="Add a custom journald drop-in without restarting",
        settings=EXTRA_SETTINGS,
        dropin_name=EXTRA_DROPIN_NAME,
        restarted=False,
        sudo=True,
        when=is_supported,
    )


async def _snapshot_dropins(
    hosts: list[Host],
) -> dict[str, tuple[ManagedDropinState, ...]]:
    """Read each managed drop-in, rejecting non-regular/unreadable paths."""
    states: dict[str, list[ManagedDropinState]] = {
        host.name: [] for host in hosts
    }
    for _name, path, _desired in MANAGED_DROPINS:
        contents = await gather_fact(hosts, FileContents, path)
        stats = await gather_fact(hosts, File, path)
        for host in hosts:
            meta = stats.get(host.name)
            content = contents.get(host.name)
            if meta is None:
                if content is not None:
                    raise SnapshotError(
                        f"{host.name}: {path} has content but no stat metadata"
                    )
                states[host.name].append(None)
                continue
            if meta is False:
                raise SnapshotError(
                    f"{host.name}: {path} exists but is not a regular file"
                )
            if not isinstance(meta, dict):
                raise SnapshotError(
                    f"{host.name}: unexpected {path} metadata: {meta!r}"
                )
            if content is None:
                raise SnapshotError(
                    f"{host.name}: cannot read existing {path}; "
                    "refusing to treat it as absent"
                )
            states[host.name].append(
                (
                    content,
                    str(meta["mode"]),
                    str(meta["user"]),
                    str(meta["group"]),
                )
            )
    return {name: tuple(values) for name, values in states.items()}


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


async def _snapshot_original(hosts: list[Host]) -> dict[str, ConfigSnapshot]:
    """Snapshot the managed drop-ins, their directory and the service state."""
    dropins = await _snapshot_dropins(hosts)
    dirs = await _snapshot_dropin_dirs(hosts)
    states = await gather_fact(hosts, SystemdServiceState, SERVICE_NAME)
    snapshot: dict[str, ConfigSnapshot] = {}
    for host in hosts:
        state = states.get(host.name)
        if state not in SNAPSHOT_SERVICE_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} running state: "
                f"{state!r}"
            )
        snapshot[host.name] = (
            dropins[host.name],
            dirs[host.name],
            state == "active",
        )
    return snapshot


async def _changed_dropins(
    hosts: list[Host],
    original: dict[str, ConfigSnapshot],
) -> frozenset[str]:
    """Read the managed drop-ins back after apply and report reload hosts.

    A host is reported changed only when the cleanup will restore or remove a
    drop-in whose post-apply content differs from the captured snapshot. An
    unreadable file counts as changed so cleanup still reloads journald.
    """
    reads = []
    for _name, path, desired in MANAGED_DROPINS:
        contents = await gather_fact(hosts, FileContents, path)
        stats = await gather_fact(hosts, File, path)
        reads.append((desired, contents, stats))
    changed: set[str] = set()
    for host in hosts:
        state = original.get(host.name)
        if state is None:
            continue
        dropins = state[0]
        for dropin, (desired, contents, stats) in zip(dropins, reads):
            content = contents.get(host.name)
            meta = stats.get(host.name)
            if dropin is None:
                # Cleanup removes the example drop-in, so a reload is needed only
                # when something is now present at the path.
                if content is not None or meta is not None:
                    changed.add(host.name)
                    break
            elif dropin[0] != desired and content != dropin[0]:
                # Cleanup installs the captured content back; missing/unreadable
                # content is treated as differing so the service is reloaded.
                changed.add(host.name)
                break
    return frozenset(changed)


def build_cleanup(
    original: dict[str, ConfigSnapshot],
    changed: Collection[str] | None = None,
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the frozen pre-deployment snapshot.

    For each managed drop-in, a host where it was absent gets the example file
    removed with ``config(present=False)``; a pre-existing drop-in is restored
    byte for byte, with its captured mode and owner. A drop-in directory the
    example created is removed after its drop-ins. The final service request
    restores journald's captured running state and restarts it only when the host
    is named in ``changed`` (a restored drop-in actually differed post-apply) and
    journald was originally running. When ``changed`` is ``None``, every host
    whose snapshot requires a drop-in restoration is treated as changed
    conservatively.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        dropins, dropin_dir_present, was_running = state
        restores_dropin = False
        for (name, path, desired), dropin in zip(MANAGED_DROPINS, dropins):
            if dropin is None:
                restores_dropin = True
                yield op(
                    systemd_journald.config,
                    name=f"Remove the example journald drop-in {name}",
                    dropin_name=name,
                    present=False,
                    restarted=False,
                    sudo=True,
                    when=is_supported,
                )
            elif dropin[0] != desired:
                restores_dropin = True
                content, mode, user, group = dropin
                yield op(
                    files.install,
                    name=f"Restore the pre-existing journald drop-in {name}",
                    content=content,
                    dest=path,
                    mode=mode,
                    user=user,
                    group=group,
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
        needs_restart = restores_dropin and (
            changed is None or host.name in changed
        )
        yield op(
            systemd.service,
            name="Restore the journald service state",
            service=SERVICE_NAME,
            running=was_running,
            restarted=needs_restart and was_running,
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
            # Undo the example drop-in whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure must
            # not replace the apply error: print it and exit non-zero only when
            # the apply succeeded.
            print("\n== Cleaning up the example journald drop-in ==")
            try:
                changed: frozenset[str] | None = await _changed_dropins(
                    hosts, snapshot
                )
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(
                    "\nWARNING: could not re-read the managed journald drop-ins: "
                    f"{exc}; treating every restored drop-in as changed",
                    file=sys.stderr,
                )
                changed = None
            cleanup_deploy = build_cleanup(snapshot, changed)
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
