# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: deploy and validate a classic Fluent Bit pipeline configuration.

The module-level streams are intentional: reemote builds the same operation
request during prepare and apply, and IO arguments are compared by identity.
``fluent_bit.configure`` rewinds each stream before reading, spools the main
configuration, validates it with ``fluent-bit --dry-run`` and only then installs
it. A changed file starts a stopped service or restarts a running one; unchanged
content produces no file or service commands.

The deploy exercises the whole ``configure`` shape: the main configuration with
its ``parsers.conf`` and ``plugins.conf`` siblings, the same request again as a
no-op, and an extra configuration at a custom ``dest`` written with
``restart_on_change=False``, an explicit mode and owner so the service is not
restarted for a file Fluent Bit does not load.

**Host prerequisite.** The example assumes Fluent Bit is already provisioned on
the target hosts: run the standalone
``provision_fluent_bit.py --inventory inventory.json --present True`` first. It
does not provision Fluent Bit itself and only imports utility constants and
functions from the helper.

Every request carries ``when=is_fluent_bit_host``: the guard admits only the
Ubuntu and RedHat families ``SUPPORTED_FAMILIES`` lists -- the two officially
supported Fluent Bit Linux package targets -- and skips other hosts such as
Alpine, which is not an officially supported target (musl libc, no vendor package
lane). Such a host renders as ``[skipped: when guard is_fluent_bit_host]`` in
plan and log and is never contacted.

The script snapshots the four managed files (content, mode and owner) and the
``fluent-bit`` service running state before deploying. A non-regular path, an
existing file that cannot be read, or a service state other than
``active``/``inactive`` fails the snapshot instead of being treated as absent or
stopped. The example is self-restoring: a cleanup deploy in ``finally`` restores
each pre-existing file byte for byte with its captured metadata or removes each
example-created file when it did not exist before, and restores the service's
original running state (restarting it when a restored file actually differs and
the service was running), even after a failed apply, so the shared host is left
as found; ``--check`` never runs the cleanup.

Run the prepare phase to get a plan and the apply phase to execute it;
``--check`` stops after the plan without changing any host. ``run`` closes its
SSH connections, and the pytest suite never runs this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_configure.py --inventory inventory.json
"""

import asyncio
import io
import json
import sys
from collections.abc import Generator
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
    SystemdServiceState,
    files,
    fluent_bit,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The Fluent Bit provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fluent_bit`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fluent_bit import SUPPORTED_FAMILIES, inventory_parser

CONFIG_PATH = "/etc/fluent-bit/fluent-bit.conf"
PARSERS_PATH = "/etc/fluent-bit/parsers.conf"
PLUGINS_PATH = "/etc/fluent-bit/plugins.conf"
ALT_CONFIG_PATH = "/etc/fluent-bit/reemote-example.conf"
SERVICE_NAME = "fluent-bit"

CONFIG_TEXT = """[SERVICE]
    Flush 1
    HTTP_Server On
    HTTP_Listen 0.0.0.0
    HTTP_Port 2020
    storage.metrics on

[INPUT]
    Name tail
    Path /var/log/syslog

[OUTPUT]
    Name stdout
    Match *
"""
PARSERS_TEXT = """[PARSER]
    Name docker
    Format json
    Time_Key time
    Time_Format %Y-%m-%dT%H:%M:%S.%L
"""
PLUGINS_TEXT = """[PLUGINS]
    Paths /opt/fluent-bit/plugins
"""
ALT_CONFIG_TEXT = """[SERVICE]
    Flush 5

[INPUT]
    Name dummy
    Tag reemote-example

[OUTPUT]
    Name stdout
    Match reemote-example
"""

# Seekable module-level streams reused across phases; ``configure`` rewinds them
# before every read.
CONFIG = io.StringIO(CONFIG_TEXT)
PARSERS = io.StringIO(PARSERS_TEXT)
PLUGINS = io.StringIO(PLUGINS_TEXT)
ALT_CONFIG = io.StringIO(ALT_CONFIG_TEXT)

# Only states whose running half is unambiguous may be snapshotted; anything else
# (None when systemctl cannot be read, failed, activating, ...) fails the
# snapshot closed rather than guessing "not running".
SNAPSHOT_SERVICE_STATES = ("active", "inactive")

ManagedFileState = tuple[str, str, str, str] | None

# Ordered (path, rendered desired content, requested mode) for every file the
# example writes and must restore.
MANAGED_FILES = (
    (CONFIG_PATH, CONFIG_TEXT, "0644"),
    (PARSERS_PATH, PARSERS_TEXT, "0644"),
    (PLUGINS_PATH, PLUGINS_TEXT, "0644"),
    (ALT_CONFIG_PATH, ALT_CONFIG_TEXT, "0640"),
)

# Per-host pre-deployment state: one content/mode/owner tuple or None per managed
# file, and whether the fluent-bit service was active.
ConfigSnapshot = tuple[tuple[ManagedFileState, ...], bool]


class SnapshotError(RuntimeError):
    """Raised when a managed path cannot be snapshotted safely."""


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact --
    the rule every ``when`` predicate follows so the guard stays stable. Fluent
    Bit publishes official packages for Ubuntu and the Red Hat family only, so an
    Alpine host is skipped on purpose and never contacted.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the main configuration, parsers and plugins, then a custom file."""
    yield op(
        fluent_bit.configure,
        name="Configure Fluent Bit",
        src=CONFIG,
        parsers=PARSERS,
        plugins=PLUGINS,
        validate=True,
        restart_on_change=True,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.configure,
        name="Reconfigure Fluent Bit (no-op)",
        src=CONFIG,
        parsers=PARSERS,
        plugins=PLUGINS,
        validate=True,
        restart_on_change=True,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.configure,
        name="Write an extra configuration without restarting",
        src=ALT_CONFIG,
        dest=ALT_CONFIG_PATH,
        validate=True,
        restart_on_change=False,
        mode="0640",
        user="root",
        group="root",
        sudo=True,
        when=is_fluent_bit_host,
    )


async def _snapshot_files(
    hosts: list[Host],
) -> dict[str, tuple[ManagedFileState, ...]]:
    """Read each managed file, rejecting non-regular/unreadable paths."""
    states: dict[str, list[ManagedFileState]] = {host.name: [] for host in hosts}
    for path, _desired, _mode in MANAGED_FILES:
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


async def _snapshot_original(hosts: list[Host]) -> dict[str, ConfigSnapshot]:
    """Snapshot the managed files and the fluent-bit service running state."""
    files_state = await _snapshot_files(hosts)
    states = await gather_fact(hosts, SystemdServiceState, SERVICE_NAME)
    snapshot: dict[str, ConfigSnapshot] = {}
    for host in hosts:
        state = states.get(host.name)
        if state not in SNAPSHOT_SERVICE_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} running state: "
                f"{state!r}"
            )
        snapshot[host.name] = (files_state[host.name], state == "active")
    return snapshot


# Filled by ``main`` after the pre-deployment snapshot; empty at import time so
# the offline harness can drain ``restore_deploy`` without connecting.
CONFIG_SNAPSHOT: dict[str, ConfigSnapshot] = {}


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore the captured configuration files and service state."""
    state = CONFIG_SNAPSHOT.get(host.name)
    if state is None:
        return
    files_state, was_running = state
    restores_file = False
    for (path, desired, _mode), file_state in zip(MANAGED_FILES, files_state):
        if file_state is None:
            restores_file = True
            yield op(
                files.file,
                name=f"Remove the example Fluent Bit file {path}",
                path=path,
                present=False,
                sudo=True,
                when=is_fluent_bit_host,
            )
        else:
            content, mode, user, group = file_state
            if content != desired:
                restores_file = True
            yield op(
                files.install,
                name=f"Restore the pre-existing Fluent Bit file {path}",
                content=content,
                dest=path,
                mode=mode,
                user=user,
                group=group,
                sudo=True,
                when=is_fluent_bit_host,
            )
    yield op(
        fluent_bit.service,
        name="Restore the Fluent Bit service state",
        service=SERVICE_NAME,
        running=was_running,
        restarted=restores_file and was_running,
        enabled=None,
        sudo=True,
        when=is_fluent_bit_host,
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
        hosts = [host for host in all_hosts if is_fluent_bit_host(host)]
        skipped = [host.name for host in all_hosts if not is_fluent_bit_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_fluent_bit_host): "
                + ", ".join(skipped)
                + " =="
            )
        snapshot = await _snapshot_original(hosts)
        CONFIG_SNAPSHOT.clear()
        CONFIG_SNAPSHOT.update(snapshot)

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
            # Restore the managed files and service whatever happened above --
            # the shared host must come back as the sweep found it. A cleanup
            # failure must not replace the apply error: print it and exit
            # non-zero only when the apply succeeded.
            print("\n== Cleaning up the example Fluent Bit configuration ==")
            try:
                _, cleanup_report, _ = await run(inventory, restore_deploy)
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
