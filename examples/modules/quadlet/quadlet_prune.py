# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: prune the Quadlet files reemote does not manage.

``quadlet.prune`` lists the source files under ``path`` (``QuadletUnits``) and
removes every one not named in ``keep_units`` -- the deploy's own inventory of
managed units -- then reloads the daemon once so the generated units disappear.
``keep_units`` is a tuple (it keys the request), and the removals run in name
order so the two phases build an identical sequence; a converged directory yields
nothing.

To keep the shared host's own units safe, the example works in a dedicated
isolated directory under the rootful source root (``PRUNE_DIR``) instead of
pruning ``/etc/containers/systemd`` itself. It creates that directory, seeds a
kept ``keep.container`` plus two stale sources of different suffix types
(``.container`` and ``.volume``), prunes with ``daemon_reload=True`` and repeats
the prune as a no-op, seeds one more stale ``.network`` source, prunes with
``daemon_reload=False`` and repeats that prune as a no-op. The seeded sources are
never started. The ``finally`` cleanup prunes the remaining seeded sources with a
``daemon-reload`` (so their generated units disappear) and removes the dedicated
directory.

The reload that follows a batch of removals is a ``systemctl daemon-reload``, so
the requests carry ``when=is_systemd_host``: on the ``Alpine`` hosts, which boot
OpenRC, the reload would fail with ``systemctl: not found``. They are planned as
skipped.

**Host prerequisite.** The supporting software is installed separately: run
``provision_quadlet.py --inventory inventory.json --present True`` first. This
example assumes Podman (which carries the Quadlet generator) is already present,
does not provision it, and only imports utility functions from that script.
``--check`` stops after printing the dry plan and makes no host changes.

Run it with::

    uv run python examples/modules/quadlet/quadlet_prune.py --inventory inventory.json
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
    format_log,
    format_plan,
    op,
    quadlet,
    run,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import inventory_parser, privilege_kwargs

# Dedicated directory under the rootful source root so the prune never touches
# unrelated units already present in /etc/containers/systemd.
PRUNE_DIR = "/etc/containers/systemd/reemote-prune-demo"
KEEP_UNIT = "keep.container"
CONTAINER_SECTIONS = (
    ("Container", (("Image", "docker.io/library/alpine:3.20"),)),
)
VOLUME_SECTIONS = (("Volume", (("Driver", "local"),)),)
NETWORK_SECTIONS = (("Network", (("Driver", "bridge"),)),)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which has no generated units to clear and no
    ``systemctl`` to reload them.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Seed an isolated source directory, prune it twice, and show no-ops."""
    privilege = privilege_kwargs(host.family)
    yield op(
        quadlet.directory,
        name="Create the prune demo directory",
        path=PRUNE_DIR,
        mode="0755",
        when=is_systemd_host,
        **privilege,
    )
    for filename, sections in (
        (KEEP_UNIT, CONTAINER_SECTIONS),
        ("old-a.container", CONTAINER_SECTIONS),
        ("old-b.volume", VOLUME_SECTIONS),
    ):
        yield op(
            quadlet.unit,
            name=f"Seed the {filename} quadlet",
            filename=filename,
            sections=sections,
            path=PRUNE_DIR,
            daemon_reload=False,
            when=is_systemd_host,
            **privilege,
        )
    yield op(
        quadlet.prune,
        name="Prune unmanaged quadlets (daemon reload)",
        path=PRUNE_DIR,
        keep_units=(KEEP_UNIT,),
        daemon_reload=True,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.prune,
        name="Repeat prune unmanaged quadlets (no-op)",
        path=PRUNE_DIR,
        keep_units=(KEEP_UNIT,),
        daemon_reload=True,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.unit,
        name="Seed the extra-c.network quadlet",
        filename="extra-c.network",
        sections=NETWORK_SECTIONS,
        path=PRUNE_DIR,
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.prune,
        name="Prune unmanaged quadlets (no daemon reload)",
        path=PRUNE_DIR,
        keep_units=(KEEP_UNIT,),
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.prune,
        name="Repeat prune unmanaged quadlets (no-op)",
        path=PRUNE_DIR,
        keep_units=(KEEP_UNIT,),
        daemon_reload=False,
        when=is_systemd_host,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Prune the remaining seeded sources (reloading) and remove the directory."""
    privilege = privilege_kwargs(host.family)
    yield op(
        quadlet.prune,
        name="Remove the seeded quadlets (daemon reload)",
        path=PRUNE_DIR,
        keep_units=(),
        daemon_reload=True,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Remove the prune demo directory",
        path=PRUNE_DIR,
        present=False,
        when=is_systemd_host,
        **privilege,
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
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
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
            print("\n== Restore pass (undo the example) ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
