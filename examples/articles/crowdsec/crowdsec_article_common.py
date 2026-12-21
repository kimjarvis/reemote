# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Inventory, preview and non-secret configuration shared by the fleet examples.

This helper loads the tagged CrowdSec fleet and refuses anything that is not
one hub plus at least one spoke of persistent Ubuntu/RedHat SSH hosts with
unique RFC1918 /32 WireGuard addresses and a valid hub endpoint. It exposes
``parser``, ``load_inventory``, ``eligible``, ``hub_entry``, ``lapi_url``, the
family-agnostic ``package_manager`` and ``shell_command``/``require_success``
guards, and an ``execute`` that previews a ``run_waves`` plan, stops at the
first barrier, and applies only on ``--apply``. Alpine is excluded because
CrowdSec ships there only in ``testing`` with no systemd unit or journald
source.
"""

import argparse
import io
import json
import re
import shlex
from ipaddress import IPv4Interface, IPv4Network
from pathlib import Path

from reemote import (
    Shell,
    act,
    apt,
    checkpoint,
    crowdsec,
    dnf,
    files,
    op,
    run_waves,
    systemd,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
INTERFACE = "wg-crowdsec"
NO_FLEET = "No CrowdSec fleet hosts in the inventory; nothing to do."
CREDENTIALS = "/etc/crowdsec/reemote-agent.yaml"
ACQUIS = "/etc/crowdsec/reemote-acquis.yaml"
ACQUIS_DIR = "/etc/crowdsec/reemote-acquis.d"
CONFIG_LOCAL = "/etc/crowdsec/config.yaml.local"
HUB_CREDENTIALS_LOCAL = "/etc/crowdsec/local_api_credentials.yaml.local"

# The two ordering drop-ins the article writes, named here so the teardown
# removes exactly what the hub and bouncer steps installed.
CROWDSEC_DROPIN = "/etc/systemd/system/crowdsec.service.d/reemote-wireguard.conf"
BOUNCER_DROPIN = (
    "/etc/systemd/system/crowdsec-firewall-bouncer.service.d/reemote-wireguard.conf"
)

# The fleet's supported inventory families. Both get the same vendor engine from
# packagecloud, the same root-owned ``/etc/crowdsec`` layout and the same
# ``wg-quick@`` systemd unit the drop-ins below order CrowdSec after. ``Alpine``
# is excluded because it fails all three: CrowdSec publishes no Alpine package
# (the distro carries one in its ``testing`` repository only), a default install
# runs OpenRC rather than the systemd unit this tunnel needs, and there is no
# journald for the acquisition source below to read.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The unit journald tags the SSH daemon's messages with, which is the one detail
# the acquisition source cannot share: Debian and Ubuntu ship ``ssh.service``,
# Enterprise Linux ships ``sshd.service``. Label the journal the same way in both
# because a wrong unit name filters the log dry and CrowdSec then detects nothing.
SSH_UNITS = {"Ubuntu": "ssh.service", "RedHat": "sshd.service"}


def acquis_text(family):
    """The SSH-only journal source carrying the labels the engine insists on."""
    return (
        "source: journalctl\n"
        f"journalctl_filter:\n  - _SYSTEMD_UNIT={SSH_UNITS[family]}\n"
        "labels:\n  type: syslog\n"
    )


def package_manager(host):
    """The family's own package operation, so one request name installs on both.

    ``apt.packages`` on Ubuntu and ``dnf.packages`` on RedHat both take the same
    ``packages`` tuple and both are idempotent on their installed-packages fact,
    which keeps the plan's request names identical across the fleet.
    """
    return apt.packages if host.family == "Ubuntu" else dnf.packages


def parser(description, *, mutating=True):
    result = argparse.ArgumentParser(description=description)
    result.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        result.add_argument("--apply", action="store_true", help="change real hosts")
    return result


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if "crowdsec" in entry.get("tags", [])]
    if not selected:
        # A reader who tags no host runs no CrowdSec example: nothing to select.
        return selected
    if len(selected) < 2:
        raise ValueError("tag one hub and at least one spoke with crowdsec")
    addresses = set()
    names = set()
    for entry in selected:
        if (
            entry["family"] not in SUPPORTED_FAMILIES
            or entry["connection"].get("connector", "ssh") != "ssh"
        ):
            raise ValueError(
                "the CrowdSec fleet requires persistent Ubuntu or RedHat SSH hosts"
            )
        name = entry["host"]
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", name) or name in names:
            raise ValueError("fleet host names must be unique lowercase DNS labels")
        names.add(name)
        if entry.get("crowdsec_role") not in {"hub", "spoke"}:
            raise ValueError("each fleet entry needs crowdsec_role=hub or spoke")
        address = IPv4Interface(entry.get("wg_address", ""))
        private = any(
            address.ip in IPv4Network(network)
            for network in (
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
            )
        )
        if address.network.prefixlen != 32 or not private:
            raise ValueError("wg_address must be an RFC1918 IPv4 /32")
        if address.ip in addresses:
            raise ValueError("WireGuard addresses must be unique")
        addresses.add(address.ip)
    hubs = [entry for entry in selected if entry["crowdsec_role"] == "hub"]
    if len(hubs) != 1:
        raise ValueError("exactly one CrowdSec hub is required")
    endpoint = hubs[0].get("wg_endpoint", "")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+:51820", endpoint):
        raise ValueError("the hub needs wg_endpoint=public-hostname:51820")
    return selected


def hub_entry(inventory):
    return next((entry for entry in inventory if entry["crowdsec_role"] == "hub"), None)


def lapi_url(hub):
    return f"http://{IPv4Interface(hub['wg_address']).ip}:8080/"


def eligible(host):
    return host.family in SUPPORTED_FAMILIES and "crowdsec" in host.tags


def shell_command(inner):
    """Keep compound syntax inside elevation, including redirects and fallbacks."""
    return f"sh -c {shlex.quote(inner)}"


def require_success(result, label):
    # Do not print arbitrary command output: a credential tool may emit secrets.
    if result["exit_status"] != 0:
        raise RuntimeError(
            f"{label} failed (exit {result['exit_status']}); inspect the host securely"
        )


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print(NO_FLEET)
        return None
    preview, _ = await run_waves(inventory, deploy, dry=True)
    print(preview.tree(show_commands=True))
    print(
        "Preview stops at the first barrier; later actions and waves are not previewed."
    )
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    report, _ = await run_waves(inventory, deploy)
    print(report.tree(show_commands=True))
    return report


def detection_config(host, hub):
    """Own an SSH-only acquisition source and the article's .local override."""
    if not eligible(host):
        return
    is_hub = host.extra["crowdsec_role"] == "hub"
    if is_hub:
        api = (
            "api:\n  server:\n    enable: true\n"
            f"    listen_uri: {IPv4Interface(hub['wg_address']).ip}:8080\n"
        )
        yield op(
            files.install,
            name="Point hub client at private LAPI",
            content=f"url: {lapi_url(hub)}\n",
            dest=HUB_CREDENTIALS_LOCAL,
            user="root",
            group="root",
            mode="0644",
            sudo=True,
        )
    else:
        api = (
            "api:\n  server:\n    enable: false\n"
            f"  client:\n    credentials_path: {CREDENTIALS}\n"
        )
    content = (
        f"crowdsec_service:\n  acquisition_path: {ACQUIS}\n"
        f"  acquisition_dir: {ACQUIS_DIR}\n" + api
    )
    yield op(
        files.install,
        name="Configure CrowdSec role",
        dest=CONFIG_LOCAL,
        content=content,
        mode="0644",
        user="root",
        group="root",
        sudo=True,
    )
    yield op(
        files.directory,
        name="Own article acquisition directory",
        path=ACQUIS_DIR,
        user="root",
        group="root",
        mode="0755",
        sudo=True,
    )
    yield op(
        crowdsec.acquis_config,
        name="Read SSH journal",
        content=io.StringIO(acquis_text(host.family)),
        path=ACQUIS,
        reload=False,
        sudo=True,
    )
    for collection in ("crowdsecurity/linux", "crowdsecurity/sshd"):
        yield op(
            crowdsec.collection,
            name=f"Install {collection}",
            collection_name=collection,
            sudo=True,
        )
    yield op(
        files.install,
        name="Order CrowdSec after the tunnel",
        dest=CROWDSEC_DROPIN,
        content=f"[Unit]\nRequires=wg-quick@{INTERFACE}.service\nAfter=wg-quick@{INTERFACE}.service\n",
        mode="0644",
        user="root",
        group="root",
        sudo=True,
    )
    report = yield checkpoint("CrowdSec configuration complete")
    result = yield act(Shell, command="crowdsec -t", sudo=True)
    require_success(result, "CrowdSec configuration validation")
    yield op(
        systemd.service,
        name="Run CrowdSec",
        service="crowdsec",
        enabled=True,
        daemon_reload=True,
        restarted=any(
            entry.changed and entry.host == host.name for entry in report.log
        ),
        sudo=True,
    )
    result = yield act(Shell, command="cscli lapi status", sudo=True)
    require_success(result, "CrowdSec LAPI authentication")
