# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the ``networkctl`` client on the Ubuntu demo hosts.

This is a *usage* example, not part of the library. The ``systemd_networkd``
module drives the ``networkctl`` client and deliberately does not install it
(the baseline's ``requires_command`` gating is dropped, so a missing binary
surfaces as ``CommandNotFoundError`` rather than a silently empty table). The
module and its examples are supported on the ``"Ubuntu"`` family only, which
this script records in :data:`SUPPORTED_FAMILIES`: Ubuntu ships ``networkctl``
inside the ``systemd`` package every Ubuntu server installs, so there is no
supporting software to install or uninstall.

The other two families are deliberately outside :data:`SUPPORTED_FAMILIES`:

* On Enterprise Linux the client lives in a separate ``systemd-networkd`` RPM
  that neither major's base image ships -- EL9's own repositories do not carry
  it and EPEL owns it -- and those images render networking with
  NetworkManager. Starting ``systemd-networkd.service`` beside NetworkManager
  would hand the same interfaces to a second manager, and with ``.network``
  units present that can re-address the link carrying the session. The
  package split and the renderer make RedHat unsupported rather than a family
  this helper installs on.
* ``"Alpine"`` runs OpenRC and has no networkd at all.

Accordingly, both directions of this script are explicit no-ops that contact
no host::

    sudo apt-get install -y systemd    # not needed: networkctl ships in it

``--present True`` (``-p True``, also accepted as ``-p=True``) completes
without changing anything on Ubuntu, reporting that ``networkctl`` is already
provided by the ``systemd`` package; ``--present False`` (``-p False``, also
accepted as ``-p=False``) likewise leaves the package alone, because removing
``systemd`` would take the init system with it. Inventory entries are
validated and listed, and any entry outside the supported family is left
untouched and never contacted.

The other example scripts in this directory assume ``networkctl`` is already
present on their hosts and do not call this script to install it; they only
import utility functions such as :func:`inventory_parser` and
:data:`SUPPORTED_FAMILIES` from here. Run this script separately to check the
hosts before the examples, or as the final teardown check afterwards.

The module is importable (``from provision_systemd_networkd import
inventory_parser``) and also runnable on its own. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``),
for example::

    uv run python examples/modules/systemd_networkd/provision_systemd_networkd.py --inventory inventory.json --present True
    uv run python examples/modules/systemd_networkd/provision_systemd_networkd.py --inventory inventory.json --present False

The basename is deliberately ``provision_systemd_networkd.py`` rather than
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

# Families the systemd_networkd examples cover. Ubuntu is the only supported
# family: its systemd package ships networkctl, while RedHat splits networkd
# into a separate RPM and renders networking with NetworkManager and Alpine
# runs OpenRC with no networkd. Any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu",)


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
    """Build the parser shared by the systemd_networkd examples for their inventory path."""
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
        help="whether networkctl should be present (True) or absent (False)",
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
        print(f"\n== No host in the 'Ubuntu' family; nothing to {action} ==")
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} networkctl on: "
        f"{', '.join(hosts)} =="
    )
    if args.present:
        print(
            "== No-op: networkctl ships in Ubuntu's systemd package and is "
            "already present; no host contacted =="
        )
        print("== networkctl ready (``networkctl list`` runs on the host) ==")
    else:
        print(
            "== No-op: Ubuntu's systemd package stays installed "
            "(networkctl ships in it); no host contacted =="
        )
        print("== networkctl teardown done (host back to its pre-provision state) ==")


if __name__ == "__main__":
    main()
