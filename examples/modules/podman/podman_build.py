# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: build and tag a Podman image from a target-side context directory.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first, which also seeds the demo context and its Containerfile under
``/srv/reemote-build``. This example does not provision Podman itself and only
imports utility functions from that script.

The branch-free ``deploy`` reads ``PodmanImages`` and exercises the build paths:
it builds the context with two tags, an explicit ``dockerfile``, ``build_args``,
``labels`` and ``pull=True``; repeats the request (no-op once every tag
exists); then rebuilds with ``force=True`` and ``no_cache=True`` for a different
version so the forced path runs too. Requests escalate with the family's own
tool -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine, which ships no
``sudo`` at all. Drop that for rootless Podman owned by the inventory user.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The script is self-restoring: its
``finally`` pass removes the demo tags and the base image the build pulled
after a real apply, never under ``--check``. ``run`` closes every connection it
opens.

Run it with::

    uv run python examples/modules/podman/podman_build.py --inventory inventory.json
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

CONTEXT = "/srv/reemote-build"
DOCKERFILE = f"{CONTEXT}/Containerfile"
TAGS = ("localhost/reemote-demo:1.0", "localhost/reemote-demo:latest")
BUILD_ARGS = (("VERSION", "1.0"),)
FORCED_BUILD_ARGS = (("VERSION", "1.1"),)
LABELS = (("purpose", "reemote-demo"),)
BASE_IMAGE = "docker.io/library/alpine:3.20"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise tagged build, no-op repeat and forced no-cache rebuild."""
    privilege = privilege_kwargs(host.family)
    yield op(
        podman.build,
        name="Build demo image",
        path=CONTEXT,
        tags=TAGS,
        dockerfile=DOCKERFILE,
        build_args=BUILD_ARGS,
        labels=LABELS,
        pull=True,
        **privilege,
    )
    yield op(
        podman.build,
        name="Repeat build demo image (no-op)",
        path=CONTEXT,
        tags=TAGS,
        dockerfile=DOCKERFILE,
        build_args=BUILD_ARGS,
        labels=LABELS,
        **privilege,
    )
    yield op(
        podman.build,
        name="Force rebuild demo image without cache",
        path=CONTEXT,
        tags=TAGS,
        dockerfile=DOCKERFILE,
        build_args=FORCED_BUILD_ARGS,
        labels=LABELS,
        no_cache=True,
        force=True,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the built tags and the base image the build pulled."""
    privilege = privilege_kwargs(host.family)
    for tag in TAGS:
        yield op(
            podman.image,
            name=f"Remove built tag {tag}",
            image=tag,
            present=False,
            **privilege,
        )
    yield op(
        podman.image,
        name="Remove the build base image",
        image=BASE_IMAGE,
        present=False,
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
