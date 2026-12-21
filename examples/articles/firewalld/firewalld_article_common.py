# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, prerequisite pass, safety checks and wave runner for the article."""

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
    """Fail before any deploy if the daemon stayed down or a required scope is missing.

    The runner calls this only after the row's ``provision`` pass, so a daemon that
    reports *down* at this point is one systemd could not bring up, an
    administrative problem rather than a converged empty firewall to plan against.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        statuses = await gather_fact(hosts, firewalld.FirewalldStatus)
        stopped = [name for name, status in statuses.items() if not status["running"]]
        if stopped:
            raise RuntimeError("firewalld did not come up on: " + ", ".join(stopped))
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


async def converge(inventory, deploy):
    """Apply an idempotent prerequisite deploy for real, ahead of any preview.

    This is the one pass a row makes without ``--apply``, and it is deliberately
    narrow: it carries the installer's two waves and nothing else, so the row's own
    rule changes still stop behind the flag. Printing the applied tree keeps that
    exception visible in the output rather than silent in the code.
    """
    print("== Provisioning firewalld ==")
    report, _ = await run_waves(inventory, deploy)
    print(report.tree(show_commands=True))


async def execute(inventory, deploy, *, apply_changes, provision=None,
                  required_zones=()):
    """Converge the prerequisite, preview the deploy, then apply it only when asked.

    ``provision`` is the installer script's own pass, handed in by every script
    that talks to the daemon rather than hidden in this runner, so a reader of any
    single example sees the prerequisite it depends on. It runs ahead of the
    preview, not only under ``--apply``, because a preview gathers its facts over
    SSH first: on a host with no ``firewall-cmd`` that read-only phase is what
    fails, with a missing-command error rather than a plan. The pass is idempotent,
    so a host that already carries firewalld sends nothing and the row's own
    mutations still stay behind ``--apply``.
    """
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    if provision is not None:
        await provision(inventory)
        await preflight(inventory, required_zones=required_zones)
    preview, _ = await run_waves(inventory, deploy, dry=True)
    print("== Preview ==")
    print(preview.tree(show_commands=True))
    print("A wave preview stops at its first barrier; later work is unknown.")
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    report, _ = await run_waves(inventory, deploy)
    print("== Applied ==")
    print(report.tree(show_commands=True))
    return report
