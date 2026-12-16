# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: reconcile a Docker Buildx builder on real Ubuntu, RedHat and Alpine hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Snapshot each host's currently active builder before anything changes.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

The deploy exercises ``buildx.builder``:

- creates the example builder with ``bootstrap=False`` and ``use=False``, plus
  ``driver``, ``driver_opts`` (``network=host``) and a staged BuildKit config
  file (``config``), so the create-time options and the no-bootstrap/no-select
  paths are covered;
- reconciles it again with ``bootstrap=True`` and ``use=True``, which inspects
  and bootstraps the inactive builder and then selects it;
- repeats the same matching request to show the no-op branch;
- requests a different platform set to show the driver/platform drift branch
  that recreates the builder;
- requests the same platforms with ``force=True`` to show a forced recreate;
- repeats with the matching platform set to show the converged no-op;
- ends with ``present=False`` to show builder removal.

Every request escalates with the family's own tool -- ``sudo`` on Ubuntu and
RedHat, passwordless ``doas`` on Alpine. The script is self-restoring: its
``finally`` pass removes the example builder and the staged config directory,
removes the temporary BuildKit driver image when the example pulled it, and
selects the originally active builder again when one was captured and is not
the example builder. The restore pass runs only after a real apply, never under
``--check``.

This example assumes Docker and Buildx are already provisioned on the hosts: run
the standalone ``provision_buildx.py --inventory inventory.json --present True``
first. This example does not provision them; it only imports utility functions
such as ``inventory_parser`` and ``privilege_kwargs`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/buildx/buildx_builder.py --inventory inventory.json
"""

import asyncio
import io
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    BuildxActiveBuilder,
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
    gather_fact,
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

BUILDER_NAME = "reemote-buildx-example"
CONFIG_DIR = "/tmp/reemote-buildx-builder"
CONFIG_PATH = f"{CONFIG_DIR}/buildkitd.toml"
DRIVER = "docker-container"
DRIVER_OPTS = (("network", "host"),)
PLATFORMS = ("linux/amd64", "linux/arm64")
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

# One module-level BuildKit config stream: ``files.put`` compares ``src`` by
# identity across the prepare and apply phases, so it is built once here rather
# than inside the generator.
BUILDKIT_CONFIG = io.BytesIO(b"[worker.oci]\n  max-parallelism = 2\n")

# Each host's pre-demo active builder, captured before the dry plan. The restore
# deploy reads only this static snapshot so its phases agree; offline it is
# empty and only unconditional requests are built.
ORIGINAL_ACTIVE: dict[str, str | None] = {}

# Each host's BuildKit driver image presence before the example runs. The
# restore deploy removes the shared image again only when the example pulled it.
ORIGINAL_BUILDKIT_IMAGE: dict[str, bool] = {}


async def _gather_active_by_family(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Gather ``BuildxActiveBuilder`` with each family's escalator."""
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results.update(
                await gather_fact(
                    hosts, BuildxActiveBuilder, **privilege_kwargs(family)
                )
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    return results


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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise the create, bootstrap, drift, force and remove builder branches."""
    privilege = privilege_kwargs(host.family)
    yield op(
        files.directory,
        name="Create buildkit config directory",
        path=CONFIG_DIR,
    )
    yield op(
        files.put,
        name="Upload buildkitd config",
        src=BUILDKIT_CONFIG,
        dest=CONFIG_PATH,
    )
    yield op(
        buildx.builder,
        name="Create builder without bootstrap",
        builder=BUILDER_NAME,
        driver=DRIVER,
        driver_opts=DRIVER_OPTS,
        config=CONFIG_PATH,
        bootstrap=False,
        use=False,
        **privilege,
    )
    yield op(
        buildx.builder,
        name="Bootstrap and select the builder",
        builder=BUILDER_NAME,
        driver=DRIVER,
        driver_opts=DRIVER_OPTS,
        config=CONFIG_PATH,
        bootstrap=True,
        use=True,
        **privilege,
    )
    yield op(
        buildx.builder,
        name="Reconcile matching builder (no-op)",
        builder=BUILDER_NAME,
        driver=DRIVER,
        driver_opts=DRIVER_OPTS,
        config=CONFIG_PATH,
        bootstrap=True,
        use=True,
        **privilege,
    )
    yield op(
        buildx.builder,
        name="Recreate builder on platform drift",
        builder=BUILDER_NAME,
        driver=DRIVER,
        platforms=PLATFORMS,
        driver_opts=DRIVER_OPTS,
        config=CONFIG_PATH,
        bootstrap=True,
        use=True,
        **privilege,
    )
    yield op(
        buildx.builder,
        name="Force recreate builder",
        builder=BUILDER_NAME,
        driver=DRIVER,
        platforms=PLATFORMS,
        driver_opts=DRIVER_OPTS,
        config=CONFIG_PATH,
        bootstrap=True,
        use=True,
        force=True,
        **privilege,
    )
    yield op(
        buildx.builder,
        name="Reconcile converged platform builder (no-op)",
        builder=BUILDER_NAME,
        driver=DRIVER,
        platforms=PLATFORMS,
        driver_opts=DRIVER_OPTS,
        config=CONFIG_PATH,
        bootstrap=True,
        use=True,
        **privilege,
    )
    yield op(
        buildx.builder,
        name="Remove the example builder",
        builder=BUILDER_NAME,
        present=False,
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example builder and config, then restore the active builder."""
    privilege = privilege_kwargs(host.family)
    yield op(
        buildx.builder,
        name="Ensure the example builder is removed",
        builder=BUILDER_NAME,
        present=False,
        **privilege,
    )
    original = ORIGINAL_ACTIVE.get(host.name)
    if original and original != BUILDER_NAME:
        yield op(
            buildx.use,
            name="Restore the original active builder",
            builder=original,
            **privilege,
        )
    yield op(
        files.directory,
        name="Remove the buildkit config directory",
        path=CONFIG_DIR,
        present=False,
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

        active = await _gather_active_by_family(supported)
        for entry in supported:
            ORIGINAL_ACTIVE[entry["host"]] = active.get(entry["host"])
        print(
            "\n== Original active builder (captured for the restore pass) =="
        )
        print(json.dumps(dict(ORIGINAL_ACTIVE), indent=2))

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
