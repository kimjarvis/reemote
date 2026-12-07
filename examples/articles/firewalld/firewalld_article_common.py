# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, safety checks and wave runner for the firewalld article."""

import argparse
import asyncio
import json
from pathlib import Path

from reemote import Host, firewalld, gather_fact, run_waves, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
HELLO_DIR = "/tmp/reemote-firewalld-article"
ZONES = ("reemote-dev", "reemote-test")
SOURCES = ("192.0.2.0/24", "198.51.100.0/24")
SERVICE = "reemote-app"
APP_PORTS = ("8080/tcp", "8443/tcp")
TEMP_PORT = "18080/tcp"
RICH_RULE = (
    'rule family="ipv4" source address="192.0.2.10/32" '
    'port port="5432" protocol="tcp" accept'
)


def is_ubuntu(host):
    return host.family == "Ubuntu"


def parser(description, *, mutating=True, reloads=False):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    if reloads:
        cli.add_argument("--allow-reload", action="store_true",
                         help="accept a host-wide reload, including loss of runtime-only rules")
        cli.add_argument("--force-reload", action="store_true",
                         help="reload even without a definition change, for recovery")
    return cli


def load_inventory(path):
    entries = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(entries)
    selected = [entry for entry in entries if entry["family"] == "Ubuntu"]
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise ValueError("use persistent SSH hosts for the firewalld examples")
    return selected


def authorize_reload(cli, args):
    if args.apply and not args.allow_reload:
        cli.error("--apply requires --allow-reload; a reload affects the whole host")


async def preflight(inventory, *, required_zones=()):
    """Fail before any deploy if the daemon or a required scope is missing."""
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        statuses = await gather_fact(hosts, firewalld.FirewalldStatus)
        stopped = [name for name, status in statuses.items() if not status["running"]]
        if stopped:
            raise RuntimeError("firewalld must already be running on: " + ", ".join(stopped))
        for permanent in (True, False):
            zones = await gather_fact(hosts, firewalld.FirewalldZones, permanent=permanent)
            for name, records in zones.items():
                missing = set(required_zones) - records.keys()
                if missing:
                    raise RuntimeError(
                        f"{name}: missing {'permanent' if permanent else 'runtime'} "
                        f"zones {sorted(missing)}; run firewalld_zones.py first"
                    )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def execute(inventory, deploy, *, apply_changes, needs_firewalld=True,
                  required_zones=()):
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    if needs_firewalld:
        await preflight(inventory, required_zones=required_zones)
    preview, _ = await run_waves(inventory, deploy, dry=True)
    print("== Preview ==")
    print(preview.tree())
    print("A wave preview stops at its first barrier; later work is unknown.")
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    report, _ = await run_waves(inventory, deploy)
    print("== Applied ==")
    print(report.tree())
    return report
