# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Ruff's formatting diff for ``src`` on every inventory host.

The script reads and validates ``inventory.json``, materializes one ``Host`` per
entry, and gathers ``RuffFormatDiff`` concurrently. The fact runs
``ruff format --check --diff``: an empty string means the files already match
the formatter, while a non-empty result is the unified diff Ruff would apply.
Connections are closed in ``finally``.

**Host prerequisite.** The demo hosts ship no Ruff in apt, dnf or apk, so the
script first awaits ``provision_ruff`` from the sibling ``provision_ruff.py`` --
which makes ``uv`` available and installs Ruff through it -- before gathering, so
``ruff format --check --diff`` runs against a real binary instead of exiting 127.

Adjust ``PATHS`` for the source tree on your targets.

Run it with::

    uv run python examples/modules/ruff/ruff_format_diff.py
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
    PrivilegeError,
    RuffFormatDiff,
    gather_fact,
    validate_inventory,
)

# The Ruff provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_ruff`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ruff import provision_ruff

PATHS = ("src",)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install uv and Ruff on every host first, so ``ruff format --check`` runs
        # against a real binary instead of exiting 127 (see provision_ruff.py).
        print("\n== Provisioning ruff (provision_ruff.py) ==")
        await provision_ruff(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        diffs = await gather_fact(hosts, RuffFormatDiff, PATHS)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: RuffFormatDiff ==")
        print(diffs[host.name] or "<already formatted>")


if __name__ == "__main__":
    asyncio.run(main())
