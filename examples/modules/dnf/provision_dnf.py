# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision dnf on the RedHat demo hosts.

This is a *usage* example, not part of the library. The reemote ``dnf``
module drives ``dnf`` and ``rpm`` on the host. The module and its examples are
supported on the ``"RedHat"`` family only, which this script records in
:data:`SUPPORTED_FAMILIES`: every RedHat family host ships ``dnf`` and ``rpm``
in its baseline image, so there is no supporting software to install or
uninstall.

``"Alpine"`` and ``"Ubuntu"`` are deliberately outside :data:`SUPPORTED_FAMILIES`;
an inventory entry of either family is left untouched and never contacted.

Accordingly, both directions of this script are explicit no-ops that contact
no host::

    sudo dnf install -y dnf rpm    # not needed: both ship in the baseline

``--present True`` (``-p True``, also accepted as ``-p=True``) completes
without changing anything on RedHat, reporting that ``dnf`` and ``rpm`` are
already provided by the baseline; ``--present False`` (``-p False``, also
accepted as ``-p=False``) likewise leaves the packages alone, because removing
``dnf`` or ``rpm`` would take the host's package manager with it. Inventory
entries are validated and listed, and any entry outside the supported family
is left untouched and never contacted.

The other example scripts in this directory assume ``dnf`` and ``rpm`` are
already present on their hosts and do not call this script to install them;
they only import utility functions such as :func:`inventory_parser` from here.
Run this script separately to check the hosts before the examples, or as the
final teardown check afterwards. Each example undoes its own host changes, so
this script owns only the supporting software.

The module is importable (``from provision_dnf import inventory_parser``)
and also runnable on its own. Pass the inventory file with ``--inventory``
(``-i``) and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/dnf/provision_dnf.py --inventory inventory.json --present True
    uv run python examples/modules/dnf/provision_dnf.py --inventory inventory.json --present False

The basename is deliberately ``provision_dnf.py`` rather than ``install.py`` or
``provision.py``: other example directories already own those module names, and
the offline example harness imports every example in one process, where a
reused basename would resolve ``from ... import`` against the wrong directory's
cached helper.
"""

import argparse
import json
import sys
from pathlib import Path

from reemote import InventoryError, validate_inventory

# Families the dnf examples cover. Every RedHat family host ships dnf and rpm
# in its baseline image; Alpine and Ubuntu are deliberately outside the
# supported set, so any other family is left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)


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
    """Build the parser shared by the dnf examples for their inventory path."""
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
        help="whether dnf should be present (True) or absent (False)",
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
            "\n== No host in the 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"dnf on: {', '.join(hosts)} =="
    )
    if args.present:
        print(
            "== No-op: dnf and rpm ship in RedHat's baseline image and are "
            "already present; no host contacted =="
        )
        print("== dnf ready (dnf/rpm run on the host) ==")
    else:
        print(
            "== No-op: RedHat's dnf and rpm packages stay installed "
            "(the baseline package manager); no host contacted =="
        )
        print(
            "== dnf teardown done "
            "(host back to its pre-provision state) =="
        )


if __name__ == "__main__":
    main()
