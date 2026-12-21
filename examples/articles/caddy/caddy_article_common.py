# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and preview/apply plumbing for the Caddy article examples.

Every script selects the Ubuntu and RedHat entries from the repository's
``inventory.json``: the ``caddy`` module installs through apt on Debian/Ubuntu and
dnf on RedHat, so both families run, while Alpine is left out because upstream
ships no Alpine Caddy package. Mutating scripts preview by default and require
``--apply`` before changing a real host. The HTTPS example additionally requires
an explicit DNS name.
"""

import argparse
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    ApplyReport,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]

# The families the ``caddy`` module installs for (apt on Debian/Ubuntu, dnf on
# RedHat). Alpine is deliberately absent: Caddy ships no Alpine package, so
# ``caddy.packages`` raises ``ValueError`` for that family.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The repository-release package the examples enable on Enterprise Linux before
# installing Caddy, whose package lives in EPEL rather than the base EL
# repositories (the same lead ``examples/modules/caddy/provision_caddy.py``
# installs). A module-level tuple so the request kwargs stay hashable and
# identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)


def _load_supported_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    supported = [entry for entry in inventory if entry["family"] in SUPPORTED_FAMILIES]
    # An inventory with no supported host is a valid no-op.
    return supported


INVENTORY = _load_supported_inventory()


def is_ubuntu(host: Host) -> bool:
    """Restrict an apt-only request (the vendor APT repository) to Ubuntu hosts."""
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """Restrict a dnf-only request (enabling EPEL) to RedHat hosts."""
    return host.family == "RedHat"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Run a family-invariant request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def parse_apply_flag(description: str, argv: list[str] | None = None) -> bool:
    """Parse the explicit opt-in to mutating the real inventory hosts."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args(argv).apply


async def execute(deploy: Deploy, *, apply_changes: bool) -> ApplyReport | None:
    """Preview over SSH, then apply only when explicitly requested."""
    try:
        print("== Ubuntu/RedHat inventory ==")
        print(", ".join(entry["host"] for entry in INVENTORY))

        if not INVENTORY:
            print("\nNo Ubuntu or RedHat hosts in the inventory; nothing to do.")
            return None
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (prepare phase, read-only) ==")
        print(format_plan(plans))
        assert report is None

        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None

        _plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Applied ==")
        assert report is not None
        print(format_log(report, show_commands=True))
        return report
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
