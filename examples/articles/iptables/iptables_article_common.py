# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared SSH inventory, isolation checks and runner for the iptables article.

Every script selects the Ubuntu and RedHat entries from the repository's
``inventory.json``: the ``iptables`` module drives the netfilter clients that
both families ship and both escalate through ``sudo``, so either family runs.
Alpine is deliberately left out -- not as an environment caveat but as a
capability gap: the Alpine demo host's running kernel carries no netfilter
modules, so a firewall fact read there raises rather than answering, and no
example runs on it. Mutating scripts preview by default and require ``--apply``
before changing a real host.
"""

import argparse
import asyncio
import json
from pathlib import Path

from reemote import Host, gather_fact, iptables, run_waves, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
LAB_DIR = "/var/lib/reemote-iptables-article"
INPUT_CHAIN = "RMA_INPUT"
RATE_CHAIN = "RMA_RATE"
FORWARD_CHAIN = "RMA_FORWARD"
PRE_CHAIN = "RMA_PREROUTING"
POST_CHAIN = "RMA_POSTROUTING"
IPV6_CHAIN = "RMA_INPUT6"
CHAINS = (
    (4, "filter", INPUT_CHAIN),
    (4, "filter", RATE_CHAIN),
    (4, "filter", FORWARD_CHAIN),
    (4, "nat", PRE_CHAIN),
    (4, "nat", POST_CHAIN),
    (6, "filter", IPV6_CHAIN),
)
# The OS families the article runs on. Alpine is absent because its kernel
# ships no netfilter; the iptables facts raise there instead of reading empty
# state, so no example targets that family.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The userspace tooling the examples need but a fresh host may not ship:
# the ``iptables``/``ip6tables`` clients (and their ``-save``/``-restore``
# wrappers) plus the kernel-module and process tools the inspection steps use.
# One name set on both families; only the package manager differs. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# prepare and apply phases.
IPTABLES_PACKAGES = ("iptables", "kmod", "procps")

SNAPSHOT4 = f"{LAB_DIR}/snapshot.v4"
SNAPSHOT6 = f"{LAB_DIR}/snapshot.v6"
CANDIDATE = f"{LAB_DIR}/candidate.v4"


def is_ubuntu(host):
    """Restrict an apt-only request (the installer's Ubuntu leg) to Ubuntu hosts."""
    return host.family == "Ubuntu"


def is_redhat(host):
    """Restrict a dnf-only request (the installer's RedHat leg) to RedHat hosts."""
    return host.family == "RedHat"


def is_ubuntu_or_redhat(host):
    """Run a family-invariant request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts after preview")
    return cli


def load_inventory(path):
    entries = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(entries)
    selected = [entry for entry in entries if entry["family"] in SUPPORTED_FAMILIES]
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise ValueError("use persistent SSH hosts for the iptables examples")
    return selected


async def preflight(inventory):
    """Refuse to edit lab chains if any existing rule jumps into them."""
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        for version, table in ((4, "filter"), (4, "nat"), (6, "filter")):
            fact_type = iptables.IptablesRules if version == 4 else iptables.Ip6tablesRules
            records = await gather_fact(hosts, fact_type, table=table)
            reserved = {chain for v, t, chain in CHAINS if (v, t) == (version, table)}
            for name, rules in records.items():
                if any(
                    rule.get("jump") in reserved
                    or any(flag in ("-g", "--goto") and value in reserved
                           for flag, value in rule.get("extras", ()))
                    for rule in rules
                ):
                    raise RuntimeError(f"{name}: lab chains are referenced; detach them before continuing")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def execute(inventory, deploy, *, apply_changes, needs_iptables=True):
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return None
    if needs_iptables:
        await preflight(inventory)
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
