# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: build container images with Docker Buildx on Ubuntu, RedHat and Alpine hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

The deploy stages a self-contained build context (``Dockerfile``, an
``extra.txt`` payload and a secret file) under ``/tmp/reemote-buildx-build/context``
with unprivileged ``files`` operations, creates a dedicated temporary builder
with ``bootstrap=True`` and ``use=False`` so the host's active selection is left
alone, then exercises ``buildx.build`` with every local option:

- a full build passing ``path``, two ``tags``, ``dockerfile``, ``build_args``,
  ``labels``, ``target``, ``platforms``, ``network``, ``cache_to`` (a local
  cache export), ``secrets``, ``pull=True``, ``builder`` and ``load=True``;
- a repeat of the same tagged, loaded build, which ``buildx.build`` skips as a
  no-op once the ``_DockerImageTags`` fact reports every tag already loaded;
- a ``force=True`` rebuild that passes ``cache_from`` (reusing the exported
  local cache), ``cache_to`` again and an explicit non-default ``build_cmd``
  prefix (``--progress=plain``);
- an untagged, unloaded ``no_cache=True`` build that shows the path which never
  consults the tag fact.

``push=True`` needs a registry to push to, so it is deliberately not exercised
live here (it is covered by the module unit tests). Every request escalates
with the family's own tool -- ``sudo`` on Ubuntu and RedHat, passwordless
``doas`` on Alpine. The script is self-restoring: its ``finally`` pass removes
the temporary builder, removes the staged directory tree (the cache is written
root-owned, so the removal is elevated), removes the two loaded image tags from
the Docker image store with elevated ``Shell`` actions, and removes the
temporary BuildKit driver image when the example pulled it. The cleanup pass
runs only after a real apply, never under ``--check``.

This example assumes Docker and Buildx are already provisioned on the hosts: run
the standalone ``provision_buildx.py --inventory inventory.json --present True``
first. This example does not provision them; it only imports utility functions
such as ``inventory_parser`` and ``privilege_kwargs`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/buildx/buildx_build.py --inventory inventory.json
"""

import asyncio
import io
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    buildx,
    files,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_buildx`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_buildx import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs

BUILD_BUILDER = "reemote-buildx-build-example"
BUILD_ROOT = "/tmp/reemote-buildx-build"
CONTEXT_DIR = f"{BUILD_ROOT}/context"
CACHE_DIR = f"{BUILD_ROOT}/cache"
DEMO_TAGS = ("reemote-buildx-demo:1.0", "reemote-buildx-demo:latest")
BUILD_ARGS = (("VERSION", "1.0"),)
LABELS = (("org.example.built-by", "reemote-buildx-example"),)
PLATFORMS = ("linux/amd64",)
DRIVER_OPTS = (("network", "host"),)
CACHE_FROM = (f"type=local,src={CACHE_DIR}",)
CACHE_TO = (f"type=local,dest={CACHE_DIR},mode=max",)
SECRETS = (f"id=demo_secret,src={CONTEXT_DIR}/secret.txt",)

# Module-level streams: ``files.put`` compares ``src`` by identity across the
# two prepare/apply phases, so they are built once here rather than inside the
# generator.
DOCKERFILE = io.BytesIO(
    b"FROM alpine:3.20 AS base\n"
    b"ARG VERSION=dev\n"
    b"RUN --mount=type=secret,id=demo_secret \\\n"
    b'    printf \'%s %s\\n\' "${VERSION}" "$(cat /run/secrets/demo_secret)"'
    b" > /version.txt\n"
    b'LABEL org.example.version="${VERSION}"\n'
    b"FROM base AS final\n"
    b"COPY extra.txt /extra.txt\n"
    b'CMD ["cat", "/version.txt", "/extra.txt"]\n'
)
EXTRA_FILE = io.BytesIO(b"extra payload\n")
SECRET_FILE = io.BytesIO(b"s3cret\n")

BUILDKIT_IMAGE = "moby/buildkit:buildx-stable-1"
IMAGE_SNAPSHOT_COMMAND = f"docker image inspect {BUILDKIT_IMAGE} >/dev/null 2>&1"
REMOVE_IMAGE_COMMAND = (
    "sh -c 'command -v docker >/dev/null 2>&1 || exit 1; "
    "if docker image inspect "
    + BUILDKIT_IMAGE
    + " >/dev/null 2>&1; then docker image rm -f "
    + BUILDKIT_IMAGE
    + " >/dev/null 2>&1 || exit 1; fi'"
)

# Idempotent tag cleanup: an absent tag is a no-op, but a missing docker binary
# or a failing tag removal is reported so the restore pass cannot hide an error.
REMOVE_TAGS_COMMAND = (
    "sh -c 'command -v docker >/dev/null 2>&1 || exit 1; "
    "docker info >/dev/null 2>&1 || exit 1; status=0; for tag in "
    + " ".join(DEMO_TAGS)
    + "; do if docker image inspect \"$tag\" >/dev/null 2>&1; then "
    "docker image rm -f \"$tag\" >/dev/null 2>&1 || status=1; fi; done; "
    "exit \"$status\"'"
)

# Each host's BuildKit driver image presence before the example runs. The
# restore pass removes the shared image again only when the example pulled it.
ORIGINAL_BUILDKIT_IMAGE: dict[str, bool] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the context, create the builder and exercise every build path."""
    privilege = privilege_kwargs(host.family)
    yield op(
        files.directory,
        name="Create build context directory",
        path=CONTEXT_DIR,
    )
    yield op(
        files.put,
        name="Upload Dockerfile",
        src=DOCKERFILE,
        dest=f"{CONTEXT_DIR}/Dockerfile",
    )
    yield op(
        files.put,
        name="Upload build context payload",
        src=EXTRA_FILE,
        dest=f"{CONTEXT_DIR}/extra.txt",
    )
    yield op(
        files.put,
        name="Upload build secret",
        src=SECRET_FILE,
        dest=f"{CONTEXT_DIR}/secret.txt",
    )
    yield op(
        buildx.builder,
        name="Create unselected example build builder",
        builder=BUILD_BUILDER,
        driver_opts=DRIVER_OPTS,
        bootstrap=True,
        use=False,
        **privilege,
    )
    yield op(
        buildx.build,
        name="Build demo image with full options",
        path=CONTEXT_DIR,
        tags=DEMO_TAGS,
        dockerfile=f"{CONTEXT_DIR}/Dockerfile",
        build_args=BUILD_ARGS,
        labels=LABELS,
        target="final",
        platforms=PLATFORMS,
        network="default",
        cache_to=CACHE_TO,
        secrets=SECRETS,
        pull=True,
        builder=BUILD_BUILDER,
        load=True,
        **privilege,
    )
    yield op(
        buildx.build,
        name="Repeat tagged loaded build (no-op)",
        path=CONTEXT_DIR,
        tags=DEMO_TAGS,
        dockerfile=f"{CONTEXT_DIR}/Dockerfile",
        build_args=BUILD_ARGS,
        labels=LABELS,
        target="final",
        platforms=PLATFORMS,
        builder=BUILD_BUILDER,
        load=True,
        **privilege,
    )
    yield op(
        buildx.build,
        name="Force rebuild from local cache",
        path=CONTEXT_DIR,
        tags=DEMO_TAGS,
        dockerfile=f"{CONTEXT_DIR}/Dockerfile",
        build_args=BUILD_ARGS,
        labels=LABELS,
        target="final",
        platforms=PLATFORMS,
        network="default",
        cache_from=CACHE_FROM,
        cache_to=CACHE_TO,
        secrets=SECRETS,
        force=True,
        builder=BUILD_BUILDER,
        load=True,
        build_cmd="docker buildx build --progress=plain",
        **privilege,
    )
    yield op(
        buildx.build,
        name="Build untagged image without cache",
        path=CONTEXT_DIR,
        dockerfile=f"{CONTEXT_DIR}/Dockerfile",
        build_args=BUILD_ARGS,
        target="final",
        platforms=PLATFORMS,
        no_cache=True,
        builder=BUILD_BUILDER,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the temporary builder and the staged context/cache tree."""
    privilege = privilege_kwargs(host.family)
    yield op(
        buildx.builder,
        name="Remove the example build builder",
        builder=BUILD_BUILDER,
        present=False,
        **privilege,
    )
    yield op(
        files.directory,
        name="Remove the staged build tree",
        path=BUILD_ROOT,
        present=False,
        **privilege,
    )


async def _gather_buildkit_image_by_family(
    entries: list[dict[str, Any]],
) -> dict[str, bool]:
    """Record whether the BuildKit driver image already exists per host."""
    results: dict[str, bool] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            action_results = await gather_action(
                hosts,
                Shell,
                command=IMAGE_SNAPSHOT_COMMAND,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in action_results.items():
            results[name] = result["exit_status"] == 0
    return results


async def _remove_tags(entries: list[dict[str, Any]]) -> None:
    """Remove the loaded demo image tags with each family's escalator."""
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=REMOVE_TAGS_COMMAND,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, REMOVE_TAGS_COMMAND, result["exit_status"], result["stderr"]
                )


async def _remove_pulled_buildkit_image(entries: list[dict[str, Any]]) -> None:
    """Remove the BuildKit driver image on hosts where it was absent before."""
    for family in SUPPORTED_FAMILIES:
        family_entries = [
            entry
            for entry in entries
            if entry.get("family") == family
            and ORIGINAL_BUILDKIT_IMAGE.get(entry["host"]) is False
        ]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            action_results = await gather_action(
                hosts,
                Shell,
                command=REMOVE_IMAGE_COMMAND,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in action_results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    REMOVE_IMAGE_COMMAND,
                    result["exit_status"],
                    result["stderr"],
                )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    supported: list[dict[str, Any]] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to manage =="
            )
            return

        image_present = await _gather_buildkit_image_by_family(supported)
        for entry in supported:
            ORIGINAL_BUILDKIT_IMAGE[entry["host"]] = image_present[entry["host"]]
        print(
            "\n== Original BuildKit image presence (captured for the restore pass) =="
        )
        print(json.dumps(dict(ORIGINAL_BUILDKIT_IMAGE), indent=2))

        plans, _, _hosts = await run(supported, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            plans, report, _hosts = await run(supported, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restore pass (undo the example) ==")
            restore_error: Exception | None = None
            try:
                await run(supported, cleanup)
            except Exception as exc:  # noqa: BLE001 - attempt every restore stage
                restore_error = exc
            try:
                await _remove_tags(supported)
            except Exception as exc:  # noqa: BLE001 - attempt every restore stage
                if restore_error is None:
                    restore_error = exc
            try:
                await _remove_pulled_buildkit_image(supported)
            except Exception as exc:  # noqa: BLE001 - attempt every restore stage
                if restore_error is None:
                    restore_error = exc
            if restore_error is not None:
                print(f"\nERROR: restore pass failed: {restore_error}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from restore_error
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
