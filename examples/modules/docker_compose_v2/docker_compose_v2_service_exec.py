# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: run one-off commands in Docker Compose services.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
   Only ``Ubuntu``, ``RedHat`` and ``Alpine`` hosts are driven; any other
   family is named in a skip line and left alone. Each request uses the
   family's own escalation tool (``sudo`` on Ubuntu and RedHat, passwordless
   ``doas`` on Alpine).
2. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

``docker_compose_v2.service_exec`` always runs ``docker compose run --rm`` and
creates a disposable container for the selected service. The deploy exercises
three shapes against the demo project under ``/srv/app``:

* An explicit argv command (``python manage.py migrate --noinput``) in the
  ``web`` service with the base plus production overlays, ``workdir="/app"``,
  a container ``env_vars`` pair and ``no_deps=True``. The command is an
  explicit argv tuple, so no shell is introduced inside the container.
  ``workdir`` is spelled out rather than trusted to the image: the demo
  project mounts the migration stub at ``/app/manage.py``, but
  ``python:3.12-alpine`` starts in ``/``, so a one-off command issued without
  it looks for ``/manage.py`` and the container exits 2 with ``can't open
  file``. ``env_vars`` supplies container environment variables; it is
  separate from the request-level ``env`` used for Compose interpolation.
* A shell command string in the ``worker`` service with ``user="root"``,
  ``workdir="/"``, ``no_deps=False`` and a custom ``compose_command`` prefix
  (``docker compose --ansi never``) over all three overlays, showing that
  string commands are handed to ``sh -c``.
* A minimal request that relies on Compose discovery (no ``files``), the
  default project name derived from the directory, and every remaining default
  (no ``user``, ``workdir`` or ``env_vars``).

``docker compose run`` has no ``--privileged`` or ``--tty`` flags (it only
offers ``--no-tty`` and capability flags), so the operation exposes neither and
raises ``OperationError`` when either is passed; privileged mode and TTY
settings belong in the Compose service definition.

The script is self-restoring: its ``finally`` pass brings the demo project
down and removes any pulled demo base images that were absent before the
example ran. The cleanup pass runs only after a real apply, never under
``--check``; a cleanup failure does not replace the apply error and exits
non-zero only when the apply succeeded.

This example assumes Docker and Compose v2 are already provisioned on the hosts:
run the standalone ``provision_docker_compose_v2.py --inventory inventory.json
--present True`` first. This example does not provision them; it only imports
utility functions such as ``inventory_parser`` and ``privilege_kwargs`` from
that script.

Edit the inventory file named by ``--inventory`` to target your own machines
before running the example.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py --inventory inventory.json
"""

import asyncio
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
    docker_compose_v2,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_docker_compose_v2`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_docker_compose_v2 import (
    SUPPORTED_FAMILIES,
    inventory_parser,
    privilege_kwargs,
)

ALL_FILES = ("compose.yaml", "compose.prod.yaml", "compose.build.yaml")
BASE_FILES = ("compose.yaml", "compose.prod.yaml")
DEMO_IMAGES = ("docker.io/library/python:3.12-alpine", "docker.io/library/alpine:3.20")
IMAGE_PRESENCE_COMMAND = (
    "sh -c 'for image in "
    + " ".join(DEMO_IMAGES)
    + "; do if docker image inspect \"$image\" >/dev/null 2>&1; "
    "then echo \"$image\"; fi; done'"
)


def _remove_images_command(images: tuple[str, ...]) -> str:
    """Build an idempotent shell command removing the named images."""
    return (
        "sh -c 'status=0; for image in "
        + " ".join(images)
        + "; do if docker image inspect \"$image\" >/dev/null 2>&1; then "
        "docker image rm -f \"$image\" >/dev/null 2>&1 || status=1; fi; done; "
        "exit \"$status\"'"
    )


async def _snapshot_images(
    entries: list[dict[str, Any]],
) -> dict[str, frozenset[str]]:
    """Record which demo images already exist on each host before the run."""
    snapshot: dict[str, frozenset[str]] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=IMAGE_PRESENCE_COMMAND,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    IMAGE_PRESENCE_COMMAND,
                    result["exit_status"],
                    result["stderr"],
                )
            snapshot[name] = frozenset(
                line.strip()
                for line in (result["stdout"] or "").splitlines()
                if line.strip()
            )
    return snapshot


async def _remove_pulled_images(
    entries: list[dict[str, Any]],
    original: dict[str, frozenset[str]],
) -> None:
    """Remove demo base images that were absent before the run."""
    groups: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
    for entry in entries:
        family = entry.get("family", "")
        name = entry["host"]
        present_before = original.get(name, frozenset())
        images = tuple(image for image in DEMO_IMAGES if image not in present_before)
        groups.setdefault((family, images), []).append(entry)
    for (family, images), group_entries in groups.items():
        if not images:
            continue
        command = _remove_images_command(images)
        hosts = [Host.from_inventory(entry) for entry in group_entries]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=command,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, command, result["exit_status"], result["stderr"]
                )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise argv, shell-string and default-discovery one-off commands."""
    privilege = privilege_kwargs(host.family)
    yield op(
        docker_compose_v2.service_exec,
        name="Run demo database migrations in a disposable web container",
        project_directory="/srv/app",
        project_name="app",
        files=BASE_FILES,
        service="web",
        command=("python", "manage.py", "migrate", "--noinput"),
        workdir="/app",
        env_vars=(("DJANGO_SETTINGS_MODULE", "app.settings.production"),),
        no_deps=True,
        **privilege,
    )
    yield op(
        docker_compose_v2.service_exec,
        name="Run shell string command in the worker service",
        project_directory="/srv/app",
        project_name="app",
        files=ALL_FILES,
        service="worker",
        command="echo service-exec-string-command",
        user="root",
        workdir="/",
        no_deps=False,
        compose_command="docker compose --ansi never",
        **privilege,
    )
    yield op(
        docker_compose_v2.service_exec,
        name="Run web service command with discovered default settings",
        project_directory="/srv/app",
        service="web",
        command=("python", "--version"),
        **privilege,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Ensure the demo project is absent in the restore pass."""
    yield op(
        docker_compose_v2.compose,
        name="Ensure demo Compose project is removed in restore pass",
        project_directory="/srv/app",
        project_name="app",
        files=ALL_FILES,
        present=False,
        remove_volumes=True,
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
                "nothing to deploy =="
            )
            return

        original_images = await _snapshot_images(supported)
        print("\n== Original demo images (captured for the restore pass) ==")
        print(
            json.dumps(
                {name: sorted(images) for name, images in original_images.items()},
                indent=2,
            )
        )

        plans, _, _hosts = await run(supported, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            _, report, _hosts = await run(supported, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restore pass (undo the example) ==")
            restore_error: Exception | None = None
            try:
                _, cleanup_report, _hosts = await run(supported, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:  # noqa: BLE001 - attempt every restore stage
                restore_error = exc
            try:
                await _remove_pulled_images(supported, original_images)
            except Exception as exc:  # noqa: BLE001 - attempt every restore stage
                if restore_error is None:
                    restore_error = exc
            if restore_error is not None:
                print(
                    f"\nERROR: restore pass failed: {restore_error}",
                    file=sys.stderr,
                )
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
