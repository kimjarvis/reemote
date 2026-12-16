# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate the installed Caddyfile and a staged path with ``caddy.validate``.

This stateless operation always runs the validator and fails the apply phase on
invalid syntax. It is useful as an explicit preflight; ``caddy.config`` also
validates staged content automatically before replacing the live Caddyfile. The
deploy validates the live default Caddyfile and, to exercise the ``path``
parameter, installs a staged Caddyfile under ``/tmp``, validates it by path and
removes it again in the same deploy; a cleanup deploy in ``finally`` removes the
staged file if a failure interrupted the apply.

The example assumes the supporting software is already present: run the
standalone ``provision_caddy.py --inventory inventory.json --present True``
first. It does not provision Caddy itself and only imports utility functions
from that script. ``--check`` stops after the dry plan and never mutates hosts.
The elevation is family-aware too, with no ``when`` guard: a stock Alpine image
ships no ``sudo`` at all -- only a passwordless ``doas`` -- so the request
spreads ``privilege_kwargs(host.family)`` from the provisioning helper.

Run it with::

    uv run python examples/modules/caddy/caddy_validate.py --inventory inventory.json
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
    caddy,
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import inventory_parser, privilege_kwargs

STAGED_PATH = "/tmp/reemote-caddy-validate.Caddyfile"
STAGED_CONTENT = ":8082 {\n\trespond \"Validate me\"\n}\n"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Validate the live Caddyfile, then a staged path, then remove the stage."""
    yield op(
        caddy.validate,
        name="Validate the live Caddyfile",
        **privilege_kwargs(host.family),
    )
    yield op(
        files.install,
        name="Stage a Caddyfile for validation by path",
        content=STAGED_CONTENT,
        dest=STAGED_PATH,
        mode="0644",
    )
    yield op(
        caddy.validate,
        name="Validate the staged Caddyfile",
        path=STAGED_PATH,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.file,
        name="Remove the staged Caddyfile",
        path=STAGED_PATH,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the staged Caddyfile if the apply left it behind."""
    yield op(
        files.file,
        name="Remove the staged Caddyfile",
        path=STAGED_PATH,
        present=False,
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

        plans, _, _ = await run(inventory, deploy, dry=True)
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
            print("\n== Cleaning up the staged Caddyfile ==")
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
