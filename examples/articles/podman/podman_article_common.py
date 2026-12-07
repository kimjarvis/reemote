# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, rootless preflight and preview-first article runner."""

import argparse
import asyncio
import json
from pathlib import Path, PurePosixPath

from reemote import (
    Host,
    Shell,
    gather_fact,
    podman,
    quadlet,
    run_waves,
    server,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
BASE_IMAGE = "docker.io/library/nginx:1.28-alpine"
PREFIX = "reemote-podman-article"
CONTAINER = f"{PREFIX}-cli"
NETWORK = f"{PREFIX}-net"
VOLUME = f"{PREFIX}-data"
UNIT = f"{PREFIX}.container"
SERVICE = f"{PREFIX}.service"
QUADLET_CONTAINER = f"{PREFIX}-web"
MANAGER_CHECK = "systemctl --user show-environment"


def is_ubuntu(host):
    return host.family == "Ubuntu"


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument(
            "--apply",
            action="store_true",
            help="apply changes to the selected SSH hosts",
        )
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] == "Ubuntu"]
    if any(entry["connection"].get("connector", "ssh") != "ssh" for entry in selected):
        raise ValueError("use persistent SSH hosts for the Podman article")
    return selected


def checked(result, host_name, purpose):
    if result["exit_status"] != 0:
        raise RuntimeError(f"{host_name}: {purpose}: {result['stderr']}")
    return result["stdout"]


async def preflight(
    inventory, *, needs_podman=True, needs_quadlet=False, needs_linger=False
):
    """Read the login identity and reject unsupported rootless environments."""
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        homes = await gather_fact(hosts, server.Home)
        users = await gather_fact(hosts, server.User)
        configs = await gather_fact(hosts, server.Env, "XDG_CONFIG_HOME")
        contexts = {}
        for host in hosts:
            home = homes[host.name]
            config = configs[host.name] or f"{home}/.config"
            if not home or home == "/" or not PurePosixPath(home).is_absolute():
                raise RuntimeError(
                    f"{host.name}: cannot determine a safe home directory"
                )
            if not PurePosixPath(config).is_absolute() or not users[host.name]:
                raise RuntimeError(
                    f"{host.name}: cannot determine the login configuration"
                )
            contexts[host.name] = {
                "home": home,
                "user": users[host.name],
                "config": config,
                "lab": f"{home}/.local/share/{PREFIX}",
                "source": f"{config}/containers/systemd",
                "generator": None,
            }
        if needs_podman:
            infos = await gather_fact(hosts, podman.PodmanSystemInfo)
            for host in hosts:
                info = infos[host.name].get("host", {})
                if info.get("security", {}).get("rootless") is not True:
                    raise RuntimeError(
                        f"{host.name}: working rootless Podman is required; run the installer first"
                    )
                if needs_quadlet and info.get("cgroupVersion") != "v2":
                    raise RuntimeError(f"{host.name}: Quadlet requires cgroup v2")
        if needs_quadlet:
            generators = await gather_fact(hosts, quadlet.QuadletGeneratorPath)
            for host in hosts:
                if not generators[host.name]:
                    raise RuntimeError(
                        f"{host.name}: no Quadlet generator; use a distribution with Podman 4.4+"
                    )
                contexts[host.name]["generator"] = generators[host.name]
                checked(
                    await Shell.process(host, command=MANAGER_CHECK),
                    host.name,
                    "user manager unavailable",
                )
                if needs_linger and not await quadlet.UserLingerEnabled.process(
                    host, users[host.name]
                ):
                    raise RuntimeError(
                        f"{host.name}: enable linger explicitly with podman_linger.py --apply"
                    )
        return contexts
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def execute(
    inventory,
    deploy,
    *,
    apply_changes,
    needs_podman=True,
    needs_quadlet=False,
    needs_linger=False,
):
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return None
    contexts = await preflight(
        inventory,
        needs_podman=needs_podman,
        needs_quadlet=needs_quadlet,
        needs_linger=needs_linger,
    )

    def configured(host):
        yield from deploy(host, contexts[host.name])

    preview, _ = await run_waves(inventory, configured, dry=True)
    print("== Preview ==")
    print(preview.tree())
    print("A wave preview stops at the first barrier; later work is unknown.")
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    report, _ = await run_waves(inventory, configured)
    print("== Applied ==")
    print(report.tree())
    return report
