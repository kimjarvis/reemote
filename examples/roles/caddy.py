# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and run Caddy with the ``caddy`` role.

Run it with::

    uv run python examples/roles/caddy.py

Requires the template extra -- the unit is rendered with Jinja2::

    uv pip install "reemote[templates]"

Demonstrates the ``caddy`` role -- the migration of ``caddy-ansible``'s
GitHub-releases path -- against every host in ``inventory.json`` that lives in
the ``"Ubuntu"`` or ``"RedHat"`` OS family (both carry systemd). The role reads
the machine architecture and the systemd version, resolves a pinned (or
``latest``) release from the GitHub API, fetches and verifies the release
tarball by its ``sha512`` checksum, unpacks it under ``caddy_home`` and installs
the binary to ``/usr/local/bin``, creates the service account, writes the
``/etc/caddy`` directories and a ``Caddyfile``, renders and installs the
``caddy.service`` unit, ensures it is running and enabled, grants the binary
``cap_net_bind_service``, and flushes the role's two handlers -- ``Restart
caddy`` (binary and unit) and ``Reload caddy`` (config).

The variables come from the inventory through :func:`~reemote.resolve_vars` --
the ``roles.caddy`` mapping below overrides the ``CaddyVars`` defaults the way
``defaults/main.yml`` does in Ansible -- and the deploy runs through
:func:`~reemote.run_waves <reemote.drivers.run_waves>`, which drives one
resumable generator per host.

Two passes demonstrate convergence: the first installs, writes and starts
everything; the second probes the installed version, skips the download pair,
writes byte-identical files, notifies neither handler and reports no change.
The dry pass plans nothing beyond the leading architecture read -- the body
parks on the ``systemctl --version`` barrier, which a preview cannot answer
without contacting the host.

The override below pins a release, the deterministic choice for a demo run.
Drop the ``version`` key to reproduce the role's default empty version: the body
then resolves the current release from the GitHub API control-side (see
``tests/roles/test_caddy.py`` for the same stream exercised offline).

Undoing the demo
----------------

``main`` ends with a teardown in a ``finally`` so a failed or interrupted run
still hands the host back: the service is stopped and disabled, its unit file
removed, systemd reloaded, and the installed binary and staged extract deleted.
The shared ``/etc/caddy`` and ``/var/log/caddy`` directories and the ``Caddyfile``
are deliberately left in place, and so is the ``www-data`` account -- a base
system user this role only checks for, never one the demo should delete.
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
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import CaddyVars, caddy
from reemote.roles.caddy import TARGET_FAMILIES, bin_path

#: The unit path and binary the teardown removes, mirrored from the role's own
#: formulas so the undo names exactly what the deploy wrote.
_UNIT_PATH = f"/etc/systemd/system/{CaddyVars().service_name}"
_STAGED = f"{CaddyVars().home}/caddy"

# Two target-family hosts plus an Alpine entry outside ``TARGET_FAMILIES``.
INVENTORY: list[dict[str, Any]] = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["web"],
        "roles": {
            "caddy": {
                "version": "2.8.4",
                "config": "http://:8080\nrespond \"Hello from Caddy!\"\n",
            },
        },
    },
    {
        # Outside the target families: the role's opening guard returns before
        # its first yield, so this host emits nothing (Alpine has OpenRC).
        "host": "legacy-db",
        "family": "Alpine",
        "connection": {
            "address": "192.0.2.12",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]

# Call-site overrides using the model's bare field names; they win over both the
# defaults and the inventory mapping. Pinning the version keeps the demo run
# deterministic.
CADDY_OVERRIDES = {"version": "2.8.4"}


def load_inventory(path: str = "inventory.json") -> list[dict[str, Any]]:
    """Read the inventory JSON dumped by ``reemote hosts show``."""
    return json.loads(Path(path).read_text())


def undo_caddy(host: Host) -> Generator[OperationRequest]:
    """Stop Caddy and remove its unit and binary; leave shared dirs and the user.

    The same static ``host.family`` guard the role's body opens with, so an
    off-target host emits nothing here either.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable caddy",
        service="caddy",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {_UNIT_PATH}",
        path=_UNIT_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after the caddy unit goes",
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove {bin_path(CaddyVars())}",
        path=bin_path(CaddyVars()),
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name=f"Remove the staged {_STAGED}",
        path=_STAGED,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the target families the role served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no target-family entries, nothing to hand back ==")
        return
    await run(entries, undo_caddy)
    print("\n== Undo pass: caddy stopped, its unit and binary removed ==")


async def main() -> None:
    inventory: list[dict[str, Any]] | None = None
    demo_ok = False
    try:
        loaded = load_inventory()
        problems = validate_inventory(loaded)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot load inventory: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"ERROR: invalid inventory: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    for problem in problems:
        print(f"WARNING: {problem}")

    try:
        vars_set = resolve_vars(
            CaddyVars, "caddy", loaded, overrides=CADDY_OVERRIDES
        )
    except (ValueError, TypeError) as exc:
        print(f"ERROR: invalid caddy variables: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    inventory = loaded
    deploy = caddy(vars_set)  # a plain factory: called, not awaited

    try:
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("=== caddy dry pass (wave preview) ===")
        print(report.tree())

        report, _hosts = await run_waves(inventory, deploy)
        print("=== caddy pass 1 (install) ===")
        print(report.tree())

        report, _hosts = await run_waves(inventory, deploy)
        print("=== caddy pass 2 (idempotence) ===")
        print(report.tree())
        demo_ok = True
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: deployment failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except ValueError as exc:
        # The role body's own hard error: an unparseable systemd banner, a
        # releases API with no tag, or a checksums file missing the archive. By
        # then waves may already be applied -- which is why the teardown runs in
        # a ``finally``.
        print(f"ERROR: caddy deploy failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
