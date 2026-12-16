# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: synchronize enrolled credentials with ``pam_u2f.sync_u2f_mappings``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots three authfiles before planning: the default ``/etc/u2f_mappings``,
a non-default demonstration file (with mode ``0440`` and a second user), and a
second non-default path written with the empty mapping tuple -- which clears
the file to empty text and exercises that documented valid form. Enrollment is
deliberately manual: run ``pamu2fcfg -u alice`` on a machine with the
authenticator attached and touch the key when prompted. Pass the resulting
``keyhandle,userkey,cosetype,options`` entry (without the ``alice:`` prefix) in
the hashable tuple below. Never pass private keys. The operation replaces the
complete centralized file, installs it as ``root:root``, defaults to mode
``0600``, and keeps credential contents out of plans and logs.

This example assumes pam-u2f is already provisioned on its hosts: run the
standalone ``provision_pam_u2f.py --inventory inventory.json --present True``
first. It does not install pam-u2f itself. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

Keep an independent root or console session open when changing authentication,
and test the new rule in a second session; remote SSH does not automatically
forward a local authenticator. Prefer a central authfile over an encrypted home
directory for login or sudo. The restore pass runs from a ``finally`` after the
apply attempt and restores all three paths from the pre-demo snapshots: a path
that existed keeps its original content, mode, user and group; a path that was
absent is removed again. The printed snapshot summary carries metadata only --
file content is never printed.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_sync_mappings.py --inventory inventory.json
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

DEFAULT_AUTHFILE = "/etc/u2f_mappings"
DEMO_AUTHFILE = "/etc/reemote-example-u2f_mappings"
EMPTY_AUTHFILE = "/etc/reemote-example-u2f_mappings_empty"

# Hashable placeholder mappings: two users on the default path (one with two
# registered keys), one user on the non-default path, and the empty tuple that
# clears the second demonstration path.
DEFAULT_MAPPINGS = (
    (
        "alice",
        (
            "KEY_HANDLE_ALICE,PUBLIC_KEY_ALICE,1,",
            "KEY_HANDLE_ALICE_2,PUBLIC_KEY_ALICE_2,1,",
        ),
    ),
    ("bob", ("KEY_HANDLE_BOB,PUBLIC_KEY_BOB,1,",)),
)
DEMO_MAPPINGS = (("carol", ("KEY_HANDLE_CAROL,PUBLIC_KEY_CAROL,1,",)),)
DEMO_MODE = "0440"
EMPTY_MAPPINGS: tuple[tuple[str, tuple[str, ...]], ...] = ()

# Per-host pre-demo file snapshots filled by ``main``; ``restore_deploy`` reads
# only these static snapshots, so its two phases agree. Offline they are empty
# and the restore removes all three files on the Ubuntu stand-in host.
PRIOR_DEFAULT: dict[str, tuple[str, str, str, str] | None] = {}
PRIOR_DEMO: dict[str, tuple[str, str, str, str] | None] = {}
PRIOR_EMPTY: dict[str, tuple[str, str, str, str] | None] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Sync the default file, a 0440 demo file and an empty demo file."""
    yield op(
        pam_u2f.sync_u2f_mappings,
        name="Install enrolled U2F credentials",
        user_mappings=DEFAULT_MAPPINGS,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        pam_u2f.sync_u2f_mappings,
        name="Install credentials in a non-default 0440 authfile",
        user_mappings=DEMO_MAPPINGS,
        authfile=DEMO_AUTHFILE,
        mode=DEMO_MODE,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        pam_u2f.sync_u2f_mappings,
        name="Clear an authfile with the empty mapping tuple",
        user_mappings=EMPTY_MAPPINGS,
        authfile=EMPTY_AUTHFILE,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore or remove all three authfiles from the snapshots."""
    if not is_supported(host):
        return
    yield from restore_file(host, DEFAULT_AUTHFILE, PRIOR_DEFAULT.get(host.name))
    yield from restore_file(host, DEMO_AUTHFILE, PRIOR_DEMO.get(host.name))
    yield from restore_file(host, EMPTY_AUTHFILE, PRIOR_EMPTY.get(host.name))


async def main(argv: list[str] | None = None) -> None:
    global PRIOR_DEFAULT, PRIOR_DEMO, PRIOR_EMPTY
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
                "nothing to synchronize =="
            )
            return

        PRIOR_DEFAULT = await snapshot_file(inventory, DEFAULT_AUTHFILE)
        PRIOR_DEMO = await snapshot_file(inventory, DEMO_AUTHFILE)
        PRIOR_EMPTY = await snapshot_file(inventory, EMPTY_AUTHFILE)
        print("\n== Original authfiles (captured for the restore pass) ==")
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
                    "empty": {
                        name: describe_snapshot(state)
                        for name, state in PRIOR_EMPTY.items()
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
