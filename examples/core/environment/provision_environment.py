# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the ``environment`` examples' supporting software.

This is a *usage* example, not part of the library -- and, like the composition
provisioner, it installs nothing. The environment directory demonstrates the
library's ``env`` request meta-parameter -- the operation counterpart of the
``env`` keyword the ``Shell``/``Script`` actions take, and the equivalent of
Ansible's task-level ``environment:`` -- which is request state, not software:
variables are spliced into the command text at render time and need nothing on
the host. Every scenario drives operations reemote already ships -- the package
managers (``apt``, ``dnf``, ``apk``) with their escalators -- on whatever the
demo hosts' baseline images provide, so there is no external tool or package a
bare host lacks and no supporting software to install or uninstall.

The payloads the scenarios work on -- nginx and the demo ``tree`` package -- are
the examples' *subjects*, not their prerequisites: each example installs what it
demonstrates and undoes its own changes in the same deploy, so a run leaves the
hosts as it found them. This script therefore exists for its CLI and its shared
parsing helpers alone: the examples import :func:`inventory_parser` from here
(never the provisioning action), and it accepts the same ``--inventory`` /
``--present`` interface as every other directory's provisioner so the sweep
tooling can call it uniformly. Both directions are explicit no-ops that contact
no host; an inventory entry of any other family is likewise left untouched and
never contacted.

The other example scripts in this directory do not call this script to install
anything; they only import utility functions such as :func:`inventory_parser`
from here. Run this script as the bookends of a directory sweep -- a
provisioning call before the examples and a deprovisioning call after -- and
let each example undo its own host changes.

The module is importable (``from provision_environment import
inventory_parser``) and also runnable on its own. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/core/environment/provision_environment.py --inventory inventory.json --present True
    uv run python examples/core/environment/provision_environment.py --inventory inventory.json --present False

The basename is deliberately ``provision_environment.py`` rather than
``install.py`` or ``provision.py``: other example directories already own
those module names, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import`` against
the wrong directory's cached helper.
"""

import argparse
import json
import sys
from pathlib import Path

from reemote import InventoryError, validate_inventory

# Families the environment examples cover. All three demo families take part in
# the scenarios; since nothing is provisioned anywhere, an entry of any other
# family is simply listed and left untouched.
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
    """Build the parser shared by the environment examples for their inventory path."""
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
        help="whether supporting software should be present (True) or absent (False)",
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
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"on: {', '.join(hosts)} =="
    )
    if args.present:
        print(
            "== No-op: no supporting software -- the ``env`` meta-parameter is "
            "request state, not software, and the environment scenarios drive "
            "operations reemote already ships (apt, dnf, apk with their "
            "escalators); each example installs and undoes its own payloads "
            "(nginx, the demo tree package); no host contacted =="
        )
        print("== environment examples ready ==")
    else:
        print(
            "== No-op: nothing to uninstall -- each example's deploy removed "
            "its own payloads, and this script never provisioned a baseline "
            "package or tool; no host contacted =="
        )
        print("== environment teardown done ==")


if __name__ == "__main__":
    main()
