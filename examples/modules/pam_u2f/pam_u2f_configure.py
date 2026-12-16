# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: configure pam-u2f with ``pam_u2f.configure_pam_u2f``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots the default ``/etc/security/pam_u2f.conf`` and a non-default
demonstration path before planning. The deploy replaces the default file with
deterministic active settings and writes a second, non-default file with a
different settings set -- exercising the operation's ``settings`` and ``path``
arguments together. Matching content with incorrect ownership or mode is
repaired without rewriting it. The operation enforces upstream's 4 KiB limit
and installs as ``root:root``/``0644``.

This example assumes pam-u2f is already provisioned on its hosts: run the
standalone ``provision_pam_u2f.py --inventory inventory.json --present True``
first. It does not install pam-u2f itself. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

The restore pass runs from a ``finally`` after the apply attempt and restores
both files from the pre-demo snapshots: a path that existed keeps its original
content, mode, user and group; a path that was absent is removed again. The
snapshots are metadata-only in the printed summary -- file content is never
printed.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_configure.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    OperationRequest,
    op,
    pam_u2f,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pam_u2f`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_example_common import (
    SnapshotError,
    describe_snapshot,
    is_supported,
    restore_file,
    run_example,
    snapshot_file,
)
from provision_pam_u2f import inventory_parser, privilege_kwargs

DEFAULT_PATH = "/etc/security/pam_u2f.conf"
DEMO_PATH = "/etc/security/reemote-example-pam_u2f.conf"

# Hashable (name, value) pairs: the default set keeps the mapping path and the
# cue/nouserok empty flags; the demonstration set adds an appid and origin with
# non-empty values and its own authfile path.
DEFAULT_SETTINGS = (
    ("authfile", "/etc/u2f_mappings"),
    ("cue", ""),
    ("nouserok", ""),
)
DEMO_SETTINGS = (
    ("appid", "pam://example.invalid"),
    ("authfile", "/var/lib/reemote-example/u2f_mappings"),
    ("cue", ""),
    ("origin", "https://example.invalid"),
)

# Per-host pre-demo file snapshots filled by ``main``; ``restore_deploy`` reads
# only these static snapshots, so its two phases agree. Offline they are empty
# and the restore removes both files on the Ubuntu stand-in host.
PRIOR_DEFAULT: dict[str, tuple[str, str, str, str] | None] = {}
PRIOR_DEMO: dict[str, tuple[str, str, str, str] | None] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Configure the default file and a non-default demonstration file."""
    yield op(
        pam_u2f.configure_pam_u2f,
        name="Configure pam-u2f",
        settings=DEFAULT_SETTINGS,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        pam_u2f.configure_pam_u2f,
        name="Configure the non-default pam-u2f file",
        settings=DEMO_SETTINGS,
        path=DEMO_PATH,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore or remove both configuration files from the snapshots."""
    if not is_supported(host):
        return
    yield from restore_file(host, DEFAULT_PATH, PRIOR_DEFAULT.get(host.name))
    yield from restore_file(host, DEMO_PATH, PRIOR_DEMO.get(host.name))


async def main(argv: list[str] | None = None) -> None:
    global PRIOR_DEFAULT, PRIOR_DEMO
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )
        if not any(is_supported(host) for host in all_hosts):
            print(
                "\n== No host in the 'Ubuntu' or 'RedHat' family; "
                "nothing to configure =="
            )
            return

        PRIOR_DEFAULT = await snapshot_file(inventory, DEFAULT_PATH)
        PRIOR_DEMO = await snapshot_file(inventory, DEMO_PATH)
        print("\n== Original pam-u2f files (captured for the restore pass) ==")
        print(
            json.dumps(
                {
                    "default": {
                        name: describe_snapshot(state)
                        for name, state in PRIOR_DEFAULT.items()
                    },
                    "demo": {
                        name: describe_snapshot(state)
                        for name, state in PRIOR_DEMO.items()
                    },
                },
                indent=2,
                sort_keys=True,
            )
        )
    except SnapshotError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
