# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage one Fluent Bit pipeline include on real Ubuntu and RedHat hosts.

``fluent_bit.pipeline_include`` installs a classic-format fragment by content or
removes it with ``present=False``. Validation is deliberately disabled because an
include fragment is not normally a complete Fluent Bit pipeline; set
``validate=True`` only for a standalone-valid configuration. The deploy installs
the include, repeats the request to show the content-based no-op, removes the
include with ``present=False``, and repeats the removal to show the removal is
idempotent too.

The module-level stream keeps its identity stable across reemote's prepare and
apply phases. Every request carries ``when=is_fluent_bit_host``: the guard admits
only the Ubuntu and RedHat families ``SUPPORTED_FAMILIES`` lists -- the two
officially supported Fluent Bit Linux package targets -- and skips other hosts
such as Alpine, which is not officially supported (musl libc, no vendor package
lane), so an Alpine host has no Fluent Bit installation to hold an include
directory. The driver renders its slot as ``[skipped: when guard
is_fluent_bit_host]`` and writes nothing.

**Host prerequisite.** The example assumes Fluent Bit is already provisioned on
the target hosts: run the standalone
``provision_fluent_bit.py --inventory inventory.json --present True`` first. It
does not provision Fluent Bit itself and only imports utility constants and
functions from the helper.

The script snapshots the include file (content, mode and owner) and whether
``/etc/fluent-bit/conf.d`` existed before deploying. A non-regular path, an
existing include that cannot be read, or a non-directory at the include directory
fails the snapshot instead of being treated as absent. The example is
self-restoring: a cleanup deploy in ``finally`` restores a pre-existing include
byte for byte with its captured metadata, removes an example-created include
through ``pipeline_include present=False``, and removes the include directory
when the example created it, even after a failed apply, so the shared host is
left as found; ``--check`` never runs it.

The example prints a dry-run plan and then applies it (``--check`` stops after
the plan without changing any host). ``run`` closes its SSH connections, and the
pytest suite never runs this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_pipeline_include.py --inventory inventory.json
"""

import asyncio
import io
import json
import sys
from collections.abc import Generator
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

INCLUDE_PATH = "/etc/fluent-bit/conf.d/inputs-auth.conf"
INCLUDE_DIR = "/etc/fluent-bit/conf.d"

INCLUDE_TEXT = """[INPUT]
    Name tail
    Path /var/log/auth.log
    Tag auth
"""

# Module-level stream reused across phases; ``pipeline_include`` rewinds it before
# every read wherever it needs the content.
PIPELINE_INCLUDE = io.StringIO(INCLUDE_TEXT)

ManagedFileState = tuple[str, str, str, str] | None

# Per-host pre-deployment state: the include content/mode/owner tuple or None,
# and whether the include directory existed.
IncludeSnapshot = tuple[ManagedFileState, bool]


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
    """Install one input fragment, repeat it, then remove it and repeat that."""
    yield op(
        fluent_bit.pipeline_include,
        name="Install Fluent Bit auth-log input",
        src=PIPELINE_INCLUDE,
        dest=INCLUDE_PATH,
        present=True,
        validate=False,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.pipeline_include,
        name="Install Fluent Bit auth-log input again (no-op)",
        src=PIPELINE_INCLUDE,
        dest=INCLUDE_PATH,
        present=True,
        validate=False,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.pipeline_include,
        name="Remove Fluent Bit auth-log input",
        src=PIPELINE_INCLUDE,
        dest=INCLUDE_PATH,
        present=False,
        validate=False,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.pipeline_include,
        name="Remove Fluent Bit auth-log input again (no-op)",
        src=PIPELINE_INCLUDE,
        dest=INCLUDE_PATH,
        present=False,
        validate=False,
        sudo=True,
        when=is_fluent_bit_host,
    )


async def _snapshot_original(hosts: list[Host]) -> dict[str, IncludeSnapshot]:
    """Snapshot the include file and whether its directory already existed."""
    contents = await gather_fact(hosts, FileContents, INCLUDE_PATH)
    stats = await gather_fact(hosts, File, INCLUDE_PATH)
    directories = await gather_fact(hosts, Directory, INCLUDE_DIR)
    snapshot: dict[str, IncludeSnapshot] = {}
    for host in hosts:
        meta = stats.get(host.name)
        content = contents.get(host.name)
        if meta is None:
            if content is not None:
                raise SnapshotError(
                    f"{host.name}: {INCLUDE_PATH} has content but no stat metadata"
                )
            file_state: ManagedFileState = None
        elif meta is False:
            raise SnapshotError(
                f"{host.name}: {INCLUDE_PATH} exists but is not a regular file"
            )
        elif not isinstance(meta, dict):
            raise SnapshotError(
                f"{host.name}: unexpected {INCLUDE_PATH} metadata: {meta!r}"
            )
        elif content is None:
            raise SnapshotError(
                f"{host.name}: cannot read existing {INCLUDE_PATH}; "
                "refusing to treat it as absent"
            )
        else:
            file_state = (
                content,
                str(meta["mode"]),
                str(meta["user"]),
                str(meta["group"]),
            )
        directory_meta = directories.get(host.name)
        if directory_meta is None:
            dir_present = False
        elif directory_meta is False:
            raise SnapshotError(
                f"{host.name}: {INCLUDE_DIR} exists but is not a directory"
            )
        elif isinstance(directory_meta, dict):
            dir_present = True
        else:
            raise SnapshotError(
                f"{host.name}: unexpected {INCLUDE_DIR} metadata: "
                f"{directory_meta!r}"
            )
        snapshot[host.name] = (file_state, dir_present)
    return snapshot


# Filled by ``main`` after the pre-deployment snapshot; empty at import time so
# the offline harness can drain ``restore_deploy`` without connecting.
INCLUDE_SNAPSHOT: dict[str, IncludeSnapshot] = {}


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore the captured include file and remove an example-created dir."""
    state = INCLUDE_SNAPSHOT.get(host.name)
    if state is None:
        return
    file_state, dir_present = state
    if file_state is None:
        yield op(
            fluent_bit.pipeline_include,
            name="Remove the example Fluent Bit pipeline include",
            src=PIPELINE_INCLUDE,
            dest=INCLUDE_PATH,
            present=False,
            validate=False,
            sudo=True,
            when=is_fluent_bit_host,
        )
    else:
        content, mode, user, group = file_state
        yield op(
            files.install,
            name="Restore the pre-existing Fluent Bit pipeline include",
            content=content,
            dest=INCLUDE_PATH,
            mode=mode,
            user=user,
            group=group,
            sudo=True,
            when=is_fluent_bit_host,
        )
    if not dir_present:
        yield op(
            files.directory,
            name="Remove the include directory created by the example",
            path=INCLUDE_DIR,
            present=False,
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
        INCLUDE_SNAPSHOT.clear()
        INCLUDE_SNAPSHOT.update(snapshot)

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
            # Restore the include file and directory whatever happened above --
            # the shared host must come back as the sweep found it. A cleanup
            # failure must not replace the apply error: print it and exit
            # non-zero only when the apply succeeded.
            print("\n== Cleaning up the example Fluent Bit pipeline include ==")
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
