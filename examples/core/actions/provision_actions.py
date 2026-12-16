# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the actions directory's supporting software.

This is a *usage* example, not part of the library. The audit answer for this
directory is: there is none. Every script under ``examples/core/actions`` is
built from plain POSIX commands -- ``uname``, ``cat``, ``printenv``, ``id``,
``sh``, ``chmod`` -- plus the connection's own scp channel and the demo hosts'
own escalators (``sudo`` on Ubuntu/RedHat, passwordless ``doas`` on the Alpine
hosts), so no script needs a tool a bare demo image lacks. The one script that
installs a package, ``deploy_action_deploy.py``, installs nginx as its own
subject -- the demonstration IS the install, probe and configure cycle -- and
hands it back again in a ``finally`` cleanup deploy; ``action_script.py``
removes the script it stages the same way. The provision and deprovision paths
below are therefore deliberate no-ops with a clear message, not invented
package transactions: running this script before and after the example sweep
brackets the directory in the standard four-step verification form, and
restoring the hosts is each example's own job.

The other example scripts in this directory assume nothing beyond the bare
inventory hosts and do not call this script; they only import utility functions
such as :func:`inventory_parser` from here.

``--present True`` (``-p True``, also accepted as ``-p=True``) and
``--present False`` (``-p False``, also accepted as ``-p=False``) both answer
the same way: the inventory file is loaded and validated, the hosts of the
supported families are named, and no host is contacted -- there is no software
to install or remove in either direction.

The module is both importable and a standalone program. Pass the inventory file
with ``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/core/actions/provision_actions.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_actions.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, gem, lxd, go, cargo, rustup and server example directories already own
those module names, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import`` against
the wrong directory's cached helper.
"""

import argparse
import json
import sys
from pathlib import Path

from reemote import InventoryError, validate_inventory

# Families the actions examples cover -- all three, because nothing here is
# family-specific: the POSIX commands run everywhere, the escalator follows the
# host's family (sudo on Ubuntu/RedHat, passwordless doas on Alpine) and the
# one package transaction names each family's own manager. An inventory entry
# of any other family is left alone entirely, matching the examples' scope.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the actions examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help=(
            "whether the directory's supporting software should be present "
            "(True) or absent (False); there is none, so either value is a "
            "no-op"
        ),
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} the actions "
        f"directory on: {', '.join(hosts)} =="
    )
    # The explicit no-op: no supporting software exists to install or remove,
    # so neither direction opens a connection -- the hosts' restoration is
    # each example's own cleanup deploy.
    print(
        "== Nothing to install or remove: every script in examples/core/actions "
        "runs plain POSIX commands (or the demo hosts' own sudo/doas); the one "
        "installing example, deploy_action_deploy.py, removes its own nginx and "
        "staged config in a finally cleanup, and action_script.py removes the "
        "script it stages =="
    )


if __name__ == "__main__":
    main()
