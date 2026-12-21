# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, rootless preflight and preview-first article runner.

The helper loads Ubuntu-only persistent SSH inventory (an empty selection is a
valid no-op), and ``preflight`` reads the login identity then drops hosts that
cannot run rootless Podman: a missing engine, cgroup v2, Quadlet generator,
user manager or lingering policy is a distribution capability that is reported
and excluded, while an unreadable home or login identity stays fatal.
``execute`` previews a ``run_waves`` plan, which stops at the first barrier,
and applies only under ``--apply``.
"""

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


def _skip(contexts, reasons, name, reason):
    """Drop one host from the roster and record why it was dropped.

    Used by :func:`preflight` for a capability the *distribution* lacks, not
    for an inventory problem: a single unsupported release should not decide
    the outcome for the releases that do support it, the way a ``when=``
    guard excludes one host at a time during a deploy.
    """
    contexts.pop(name, None)
    reasons[name] = f"{name}: {reason}"
    print(f"{name}: skipped: {reason}")


async def preflight(
    inventory, *, needs_podman=True, needs_quadlet=False, needs_linger=False
):
    """Read the login identity and drop hosts that cannot run rootless Podman.

    A host whose engine, cgroup layout, Quadlet generator, user manager or
    lingering policy is unsuitable is reported and excluded from the returned
    contexts, rather than aborting the whole run: one unsupported Ubuntu
    release in the roster (for example one predating Podman 4.4) should not
    decide the outcome for the releases that do support it. Only a login
    identity that cannot be read at all stays fatal, since that is an
    inventory problem rather than a distribution capability. When no host
    survives the checks, the run still raises so a preview never reads as a
    successful no-op; ``execute`` and ``podman_inspect.py`` filter their
    inventory to the returned contexts before deploying.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    reasons = {}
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
                    _skip(
                        contexts,
                        reasons,
                        host.name,
                        "working rootless Podman is required; run the installer first",
                    )
                elif needs_quadlet and info.get("cgroupVersion") != "v2":
                    _skip(contexts, reasons, host.name, "Quadlet requires cgroup v2")
        if needs_quadlet:
            generators = await gather_fact(hosts, quadlet.QuadletGeneratorPath)
            for host in hosts:
                if host.name not in contexts:
                    continue
                if not generators[host.name]:
                    _skip(
                        contexts,
                        reasons,
                        host.name,
                        "no Quadlet generator; use a distribution with Podman 4.4+",
                    )
                    continue
                contexts[host.name]["generator"] = generators[host.name]
                manager = await Shell.process(host, command=MANAGER_CHECK)
                if manager["exit_status"] != 0:
                    _skip(
                        contexts,
                        reasons,
                        host.name,
                        f"user manager unavailable: {manager['stderr']}",
                    )
                    continue
                if needs_linger and not await quadlet.UserLingerEnabled.process(
                    host, users[host.name]
                ):
                    _skip(
                        contexts,
                        reasons,
                        host.name,
                        "enable linger explicitly with podman_linger.py --apply",
                    )
        if not contexts:
            joined = "; ".join(reasons.values()) or "no eligible hosts"
            raise RuntimeError(
                f"no Ubuntu host in the inventory can run this example: {joined}"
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
    selected = [entry for entry in inventory if entry["host"] in contexts]

    def configured(host):
        yield from deploy(host, contexts[host.name])

    preview, _ = await run_waves(selected, configured, dry=True)
    print("== Preview ==")
    print(preview.tree(show_commands=True))
    print("A wave preview stops at the first barrier; later work is unknown.")
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    report, _ = await run_waves(selected, configured)
    print("== Applied ==")
    print(report.tree(show_commands=True))
    return report
