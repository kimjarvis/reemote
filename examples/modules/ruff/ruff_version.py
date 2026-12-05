# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the installed Ruff version from every inventory host.

The script reads and validates ``inventory.json``, materializes one ``Host`` per
entry, and uses the read-only ``gather_fact`` driver helper to run
``RuffVersion`` concurrently. ``ruff --version`` is guarded by ``command -v``, so
a host without Ruff reports ``None`` instead of failing. Connections are closed
in ``finally`` and answers are printed in inventory order as JSON.

**Host prerequisite.** The demo hosts ship no Ruff in apt, dnf or apk, so the
script first awaits ``provision_ruff`` from the sibling ``provision_ruff.py`` --
which makes ``uv`` available and installs Ruff through it -- before gathering, so
the version fact resolves to a real ``0.17.2`` rather than ``None`` on every host.

Run it with::

    uv run python examples/modules/ruff/ruff_version.py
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
    RuffVersion,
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
        # Install uv and Ruff on every host first, so ``ruff --version`` resolves
        # to a real binary instead of returning None (see provision_ruff.py).
        print("\n== Provisioning ruff (provision_ruff.py) ==")
        await provision_ruff(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        versions = await gather_fact(hosts, RuffVersion)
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
        print(f"== {host.name}: RuffVersion ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
