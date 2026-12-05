# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Locate the Ruff executable on every inventory host.

The script reads and validates ``inventory.json``, materializes one ``Host`` per
entry, and gathers ``RuffPath`` concurrently. The fact uses the shell builtin
``command -v`` and returns the executable path or ``None`` when Ruff is not on
``PATH``. Connections are closed in ``finally`` and answers are printed in
inventory order as JSON.

**Host prerequisite.** The demo hosts ship no Ruff in apt, dnf or apk, so the
script first awaits ``provision_ruff`` from the sibling ``provision_ruff.py`` --
which makes ``uv`` available and installs Ruff through it -- before gathering, so
``command -v ruff`` resolves to the installed binary rather than ``None``.

Run it with::

    uv run python examples/modules/ruff/ruff_path.py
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
    RuffPath,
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


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install uv and Ruff on every host first, so ``command -v ruff`` resolves
        # to the installed binary instead of None (see provision_ruff.py).
        print("\n== Provisioning ruff (provision_ruff.py) ==")
        await provision_ruff(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        paths = await gather_fact(hosts, RuffPath)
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
        print(f"== {host.name}: RuffPath ==")
        print(json.dumps(paths[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
