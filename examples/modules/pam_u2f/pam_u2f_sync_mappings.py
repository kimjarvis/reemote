# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: synchronize enrolled credentials with ``pam_u2f.sync_u2f_mappings``.

Enrollment is deliberately manual: run ``pamu2fcfg -u alice`` on a machine with
the authenticator attached and touch the key when prompted. Pass the resulting
``keyhandle,userkey,cosetype,options`` entry (without the ``alice:`` prefix) in
the hashable tuple below. Never pass private keys. The operation replaces the
complete centralized file, installs it as ``root:root`` with mode ``0600``, and
keeps credential contents out of plans and logs.

Keep an independent root or console session open when changing authentication.
Prefer a central authfile over an encrypted home directory for login or sudo.
The elevation is family-aware, with no ``when`` guard: a stock Alpine image
ships no ``sudo`` at all -- only a passwordless ``doas`` -- so the request
spreads ``privilege_kwargs(host.family)`` from the table below, the spelling
``files_download_url.py`` establishes. Edit the inventory before running; ``run``
closes every connection it opens.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_sync_mappings.py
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

# The escalation tool per OS family: the mapping file is root-owned 0600, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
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
    """Replace the example placeholder with a manually enrolled credential."""
    yield op(
        pam_u2f.sync_u2f_mappings,
        name="Install enrolled U2F credentials",
        user_mappings=(("alice", ("KEY_HANDLE,PUBLIC_KEY,1,",)),),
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
