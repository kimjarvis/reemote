# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``pam_u2f.PamServiceU2fRule`` for the sudo PAM stack.

The script reads and validates ``inventory.json`` and checks for an active
``auth`` rule naming ``pam_u2f.so`` in ``/etc/pam.d/sudo``. Comments and rules
for other PAM module types do not count. The fact is read-only; connections
close in ``finally``.

The elevation is family-aware, with no ``when`` guard: a stock Alpine image
ships no ``sudo`` at all -- only a passwordless ``doas`` -- so the hosts are
gathered family by family, each group with its own escalator from the table
below, the spelling ``crontab_cron_files.py`` establishes. The ``service``
argument names the PAM stack to inspect, not the escalation tool.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_service_rule.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PamServiceU2fRule,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The escalation tool per OS family: the read needs root, but a stock Alpine
# image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``gather_fact`` forwards its keyword arguments to every host it fans out
    to, so exactly one of ``sudo``/``doas``/``su`` is set per family here and it
    stays distinct from ``service``, which names the PAM stack. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather family by family: the escalator comes from the static family,
        # not from a fixed sudo=True that a sudo-less Alpine cannot honor.
        by_family: dict[str, list[Host]] = {}
        for host in hosts:
            by_family.setdefault(host.family, []).append(host)
        enabled: dict[str, object] = {}
        for family, group in by_family.items():
            enabled.update(
                await gather_fact(
                    group,
                    PamServiceU2fRule,
                    service="sudo",
                    **privilege_kwargs(family),
                )
            )
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: PamServiceU2fRule ==")
        print(json.dumps(enabled[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
