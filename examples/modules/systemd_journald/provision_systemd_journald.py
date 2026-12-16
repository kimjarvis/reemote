# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision systemd-journald on the Ubuntu and RedHat demo hosts.

This is a *usage* example, not part of the library. The reemote
``systemd_journald`` module drives ``systemd-journald`` and the ``journalctl``
and ``systemd-analyze`` clients and deliberately does not install the daemon
(the baseline's ``requires_command`` gating is dropped, so a missing binary
surfaces as ``CommandNotFoundError`` rather than a silently empty result). The
module and its examples are supported on the ``"Ubuntu"`` and ``"RedHat"``
families only, which this script records in :data:`SUPPORTED_FAMILIES`: both
families ship ``systemd-journald``, ``journalctl`` and ``systemd-analyze``
inside the baseline ``systemd`` package, so there is no supporting software to
install or uninstall.

``"Alpine"`` runs OpenRC and has no systemd, so it is deliberately outside
:data:`SUPPORTED_FAMILIES`; an inventory entry of that family is left
untouched and never contacted.

Accordingly, both directions of this script are explicit no-ops that contact
no host::

    sudo apt-get install -y systemd    # not needed: journald ships in it

``--present True`` (``-p True``, also accepted as ``-p=True``) completes
without changing anything on Ubuntu or RedHat, reporting that systemd-journald
is already provided by the baseline ``systemd`` package; ``--present False``
(``-p False``, also accepted as ``-p=False``) likewise leaves the package
alone, because removing ``systemd`` would take the init system with it.
Inventory entries are validated and listed, and any entry outside the
supported families is left untouched and never contacted.

The other example scripts in this directory assume systemd-journald is already
present on their hosts and do not call this script to install it; they only
import utility functions such as :func:`inventory_parser` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to check the
hosts before the examples, or as the final teardown check afterwards. Each
example undoes its own host changes (or documents a maintenance action as
irreversible), so this script owns only the supporting software.

The module is importable (``from provision_systemd_journald import
inventory_parser``) and also runnable on its own. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/modules/systemd_journald/provision_systemd_journald.py --inventory inventory.json --present True
    uv run python examples/modules/systemd_journald/provision_systemd_journald.py --inventory inventory.json --present False

The basename is deliberately ``provision_systemd_journald.py`` rather than
``install.py`` or ``provision.py``: other example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
"""

import argparse
import json
import sys
from pathlib import Path

from reemote import InventoryError, validate_inventory

# Families the systemd_journald examples cover. Ubuntu and RedHat ship
# systemd-journald in the baseline systemd package; Alpine runs OpenRC and has
# no systemd, so any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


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
    """Build the parser shared by the systemd_journald examples for their inventory path."""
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
            "whether systemd-journald should be present (True) "
            "or absent (False)"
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
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"systemd-journald on: {', '.join(hosts)} =="
    )
    if args.present:
        print(
            "== No-op: systemd-journald ships in Ubuntu's and RedHat's "
            "baseline systemd package and is already present; no host contacted =="
        )
        print("== systemd-journald ready (journalctl runs on the host) ==")
    else:
        print(
            "== No-op: Ubuntu's and RedHat's systemd package stays installed "
            "(systemd-journald ships in it); no host contacted =="
        )
        print(
            "== systemd-journald teardown done "
            "(host back to its pre-provision state) =="
        )


if __name__ == "__main__":
    main()
