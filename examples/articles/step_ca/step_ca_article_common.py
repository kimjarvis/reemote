# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit SSH inventory loading and preview/apply for the step_ca article.

Every script selects the Ubuntu and RedHat entries of the inventory: the CA is
fetched as a static amd64 binary and run under a systemd unit, so both families
build the same lab, while Alpine is excluded for want of systemd. See
``SUPPORTED_FAMILIES`` for the full rationale.
"""

import argparse
import json
from pathlib import Path

from reemote import apt, dnf, format_log, format_plan, run, validate_inventory

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"

# The families the lab runs on. Both install ``ca-certificates``/``curl`` from
# their own base repositories, both run the static amd64 Go ``step``/``step-ca``
# binaries, and both manage the CA through the ``step-ca.service`` systemd unit
# the service script installs. ``Alpine`` is left out because it boots OpenRC
# rather than systemd, so ``step_ca.configure_service`` has no unit manager to
# reconcile there -- a genuine capability boundary, not a missing package.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The pinned Smallstep release. ``step`` and ``step-ca`` ship as separate
# GitHub release archives, each with a published SHA-256 digest, so both
# digests are supplied to ``step_ca.install_binaries`` rather than a "latest".
STEP_VERSION = "0.28.2"
CLI_URL = (
    "https://github.com/smallstep/cli/releases/download/v{version}"
    "/step_linux_{version}_amd64.tar.gz"
)
CA_URL = (
    "https://github.com/smallstep/certificates/releases/download/v{version}"
    "/step-ca_linux_{version}_amd64.tar.gz"
)
CLI_SHA256 = "2908f3c7d90181eec430070b231da5c0861e37537bf8e2388d031d3bd6c7b8c6"
CA_SHA256 = "228541a964f8122d3c90d225f1e443fee29bc674d80d1e3a7642e3844e9512d2"

# One lab layout shared by every script: a single ``STEPPATH`` under
# /etc/step-ca, and a CA listening on an unprivileged loopback port so the
# unit needs no CAP_NET_BIND_SERVICE grant.
STEPPATH = "/etc/step-ca"
CONFIG_PATH = f"{STEPPATH}/config/ca.json"
SECRETS_DIR = f"{STEPPATH}/secrets"
DATA_DIR = f"{STEPPATH}/db"
CERTS_DIR = f"{STEPPATH}/certs"
PASSWORD_FILE = f"{SECRETS_DIR}/password.txt"
ROOT_CERT = f"{CERTS_DIR}/root_ca.crt"
UNIT_PATH = "/etc/systemd/system/step-ca.service"
SERVICE = "step-ca.service"
CA_NAME = "Reemote Lab CA"
CA_DNS = ("localhost", "ca.lab.example")
CA_ADDRESS = "localhost:9000"
CA_URL_BASE = f"https://{CA_ADDRESS}"
INITIAL_PROVISIONER = "admin"
ACME_PROVISIONER = "internal"
CI_PROVISIONER = "ci"

# A demo-only CA password. A production CA provisions this file from a secrets
# manager; the repository never carries a real one, and the step commands
# always receive ``--password-file`` rather than the password itself.
DEMO_PASSWORD = "reemote-step-ca-demo-password\n"


def parser(description, *, mutating=True):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--inventory", type=Path, default=INVENTORY_PATH)
    if mutating:
        cli.add_argument("--apply", action="store_true", help="change real hosts")
    return cli


def load_inventory(path):
    inventory = json.loads(path.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    selected = [entry for entry in inventory if entry["family"] in SUPPORTED_FAMILIES]
    # An inventory with no supported host is a valid no-op.
    if any(
        entry["connection"].get("connector", "ssh") != "ssh" for entry in selected
    ):
        raise ValueError("use persistent SSH hosts for the step_ca examples")
    return selected


def is_ubuntu_or_redhat(host):
    """Run a family-neutral request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def package_manager(host):
    """The family's own package operation, so one request name installs on both.

    ``apt.packages`` on Ubuntu and ``dnf.packages`` on RedHat both take the same
    ``packages`` tuple and both are idempotent on their installed-packages fact,
    which keeps the plan's request names identical across the lab.
    """
    return apt.packages if host.family == "Ubuntu" else dnf.packages


async def execute(inventory, deploy, *, apply_changes):
    if not inventory:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return None
    plans, report, _ = await run(inventory, deploy, dry=True)
    print("== Preview ==")
    print(format_plan(plans))
    assert report is None
    if not apply_changes:
        print("Preview only; pass --apply to change the hosts.")
        return None
    _, report, _ = await run(inventory, deploy)
    assert report is not None
    print("== Applied ==")
    print(format_log(report, show_commands=True))
    return report
