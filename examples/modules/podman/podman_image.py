# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: pull and remove a Podman image with tag-based idempotence.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first. This example does not provision Podman itself and only imports utility
functions from that script.

The branch-free ``deploy`` reads ``PodmanImages``: it pulls a versioned nginx
tag, repeats the request (no-op because the tag is present), pulls it again
with ``force=True`` to show the forced refresh path, then removes it with
``present=False`` and repeats the removal to show the absent no-op. Requests
escalate with the family's own tool -- ``sudo`` on Ubuntu and RedHat, ``doas``
on Alpine, which ships no ``sudo`` at all. Drop that for rootless Podman owned
by the inventory user.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The script is self-restoring: its
``finally`` pass removes the image again after a real apply, never under
``--check``. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/podman/podman_image.py --inventory inventory.json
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
    podman,
    run,
    validate_inventory,
)

# The podman provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_podman_runtime`` resolves whether the example
# is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman_runtime import inventory_parser, privilege_kwargs

IMAGE = "docker.io/library/nginx:1.27-alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise pull, no-op, forced pull, remove and absent no-op."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.image,
        name="Pull nginx 1.27 image",
        image=IMAGE,
        **privilege,
    )
    yield op(
        podman.image,
        name="Repeat pull nginx 1.27 image (no-op)",
        image=IMAGE,
        **privilege,
    )
    yield op(
        podman.image,
        name="Force pull nginx 1.27 image",
        image=IMAGE,
        force=True,
        **privilege,
    )
    yield op(
        podman.image,
        name="Remove nginx 1.27 image",
        image=IMAGE,
        present=False,
        **privilege,
    )
    yield op(
        podman.image,
        name="Repeat remove nginx 1.27 image (no-op)",
        image=IMAGE,
        present=False,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo image if the example left it behind."""
    yield op(
        podman.image,
        name="Remove the demo image",
        image=IMAGE,
        present=False,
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
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
