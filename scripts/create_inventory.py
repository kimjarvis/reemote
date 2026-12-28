# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create host inventory files from the guest rosters in ``guests/``.

Every ``*.json`` file under ``guests/`` is read as a list of guest entries --
each with ``vmid``, ``template``, ``name``, ``mac``, ``image`` and ``family`` --
and written to ``inventory/`` as the matching host inventory. The address comes
from the MAC's last two octets, the login from the family, and the entry is
validated with ``validate_inventory`` before it is written.

Each guest file keeps its name in ``inventory/``. Run it with::

    uv run python scripts/create_inventory.py
"""

import json
from pathlib import Path

from reemote import validate_inventory

ROOT = Path(__file__).resolve().parent.parent
GUESTS_DIR = ROOT / "guests"
INVENTORY_DIR = ROOT / "inventory"

NETWORK = "192.168.0"
KEY_PATH = "~/.ssh/id_ed25519"
USERS = {"RedHat": "supervisor", "Ubuntu": "supervisor", "Alpine": "alpine"}


def octet(mac: str) -> int:
    """The last octet of the IPv4 address a ``BC:24:11`` guest MAC is bound to."""
    return int("".join(mac.split(":")[-2:]))


def guest_inventory(guests: list[dict]) -> list[dict]:
    """The host inventory the guest roster implies, validated on the way out."""
    inventory = [
        {
            "host": guest["name"],
            "family": guest["family"],
            "connection": {
                "address": f"{NETWORK}.{octet(guest['mac'])}",
                "username": USERS[guest["family"]],
                "known_hosts": None,
                "key_path": KEY_PATH,
            },
        }
        for guest in guests
    ]
    validate_inventory(inventory)
    return inventory


def main() -> None:
    INVENTORY_DIR.mkdir(parents=True, exist_ok=True)
    guest_files = sorted(GUESTS_DIR.glob("*.json"))
    if not guest_files:
        raise SystemExit(f"no guest files found in {GUESTS_DIR}")
    for guest_file in guest_files:
        guests = json.loads(guest_file.read_text(encoding="utf-8"))
        destination = INVENTORY_DIR / guest_file.name
        destination.write_text(
            json.dumps(guest_inventory(guests), indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"{guest_file.relative_to(ROOT)} -> {destination.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
