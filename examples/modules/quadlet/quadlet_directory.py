# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a rootless Quadlet source directory exists with the right owner.

``quadlet.directory`` creates the generator source directory when absent and
re-applies only the mode/ownership that differs, so a repeat deploy converges.
For a rootless Quadlet the tree lives under the user's ``~/.config`` and is owned
by that user; because the inventory logs in as a *different* user, the request
carries the family's escalator and the matching run-AS privilege section, so it
runs as ``sudo -u admin``. The deploy exercises the create branch, the repeat
no-op, a mode change from ``0755`` to ``0700`` (and its no-op repeat), a change
back to ``0755``, removal with ``present=False`` and a repeated removal no-op.
The ``finally`` cleanup removes the directory again if the example left it
behind.

**Host prerequisite.** The supporting software and rootless principal are
provisioned separately: run ``provision_quadlet.py --inventory inventory.json
--present True`` first. It creates the ``admin`` user with its home and enables
its lingering, so the directory has a real, admin-owned parent. This example
assumes that user exists, does not provision it, and only imports utility
functions from that script. ``--check`` stops after printing the dry plan and
makes no host changes. The shared inventory logs in as another user, so ``main``
attaches ``run_as_kwargs(family, "admin")`` to every entry and the request
spreads ``privilege_kwargs(host.family)``, so the driver runs the whole
``mkdir``/``chmod``/``chown`` as that user -- writing into ``admin``'s own
``/home/admin`` and leaving the directory owned by them. The operation's
existence/mode/owner probe rides the same escalation flags, so it reads the
directory as ``admin`` too: ``admin``'s home may not be traversable by the
login user (its mode is distro-dependent), so an unprivileged probe can report
the directory absent and the repeat would never converge. The two must move
together: the driver reads ``sudo_user`` only for a sudo request and
``doas_user`` only for a doas one.

The directory itself is only half of a rootless Quadlet: the tree exists so
systemd's per-user manager picks the generated units up, and the ``admin``
principal is usable for that purpose only once ``loginctl enable-linger`` has
kept its manager running -- a tool an OpenRC host has no equivalent of. The
request therefore carries ``when=is_systemd_host``, the same scope the rest of the
quadlet examples use.

Run it with::

    uv run python examples/modules/quadlet/quadlet_directory.py --inventory inventory.json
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
from provision_quadlet import (
    QUADLET_USER,
    inventory_parser,
    privilege_kwargs,
    run_as_kwargs,
)

DIRECTORY_PATH = f"/home/{QUADLET_USER}/.config/containers/systemd"


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC: it has no per-user systemd manager to read the
    tree and no ``loginctl`` to keep one up.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise create, no-op, mode update and remove branches of the directory."""
    privilege = privilege_kwargs(host.family)
    yield op(
        quadlet.directory,
        name="Prepare the user quadlet directory",
        path=DIRECTORY_PATH,
        mode="0755",
        owner=QUADLET_USER,
        group=QUADLET_USER,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Repeat prepare the user quadlet directory (no-op)",
        path=DIRECTORY_PATH,
        mode="0755",
        owner=QUADLET_USER,
        group=QUADLET_USER,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Tighten the user quadlet directory mode",
        path=DIRECTORY_PATH,
        mode="0700",
        owner=QUADLET_USER,
        group=QUADLET_USER,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Repeat tighten the user quadlet directory mode (no-op)",
        path=DIRECTORY_PATH,
        mode="0700",
        owner=QUADLET_USER,
        group=QUADLET_USER,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Restore the user quadlet directory mode",
        path=DIRECTORY_PATH,
        mode="0755",
        owner=QUADLET_USER,
        group=QUADLET_USER,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Remove the user quadlet directory",
        path=DIRECTORY_PATH,
        present=False,
        when=is_systemd_host,
        **privilege,
    )
    yield op(
        quadlet.directory,
        name="Repeat remove the user quadlet directory (no-op)",
        path=DIRECTORY_PATH,
        present=False,
        when=is_systemd_host,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the user's Quadlet source directory if the example left it behind."""
    yield op(
        quadlet.directory,
        name="Remove the user quadlet directory",
        path=DIRECTORY_PATH,
        present=False,
        when=is_systemd_host,
        **privilege_kwargs(host.family),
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
        # Run the deploy as admin so the request writes into that user's own
        # /home/admin tree, through the escalator that family actually ships.
        for entry in inventory:
            entry["privilege"] = {
                **entry.get("privilege", {}),
                **run_as_kwargs(entry["family"], QUADLET_USER),
            }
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
