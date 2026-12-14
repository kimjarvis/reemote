# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: configure pam-u2f with ``pam_u2f.configure_pam_u2f``.

The script reads and validates ``inventory.json`` and replaces the complete
``/etc/security/pam_u2f.conf`` with deterministic active settings. Matching
content with incorrect ownership or mode is repaired without rewriting it. The
operation enforces upstream's 4 KiB limit and installs as ``root:root``/``0644``.
The elevation is family-aware, with no ``when`` guard: a stock Alpine image ships
no ``sudo`` at all -- only a passwordless ``doas`` -- so each request spreads
``privilege_kwargs(host.family)`` from the table below, the spelling
``files_download_url.py`` establishes. Edit the settings and inventory before
running; ``run`` closes its connections.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_configure.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    pam_u2f,
    run,
    validate_inventory,
)

# The escalation tool per OS family: the write needs root, but a stock Alpine
# image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Render the complete desired configuration as hashable pairs."""
    yield op(
        pam_u2f.configure_pam_u2f,
        name="Configure pam-u2f",
        settings=(("authfile", "/etc/u2f_mappings"), ("cue", "")),
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        _plans, report, _hosts = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
