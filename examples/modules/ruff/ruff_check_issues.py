# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Ruff lint diagnostics for ``src_demo`` on every inventory host.

The script reads and validates ``inventory.json``, materializes one ``Host`` per
entry, and gathers ``RuffCheckIssues`` concurrently. Ruff exits 1 when it finds
diagnostics; the fact accepts that normal status and parses the JSON array of
rule codes, messages, locations, and fix metadata. A missing Ruff executable is
reported as ``CommandNotFoundError``. Connections are closed in ``finally``.

**Host prerequisite.** The demo hosts ship no Ruff and no source tree, so the
script first awaits ``provision_ruff`` from the sibling ``provision_ruff.py`` --
which makes ``uv`` available, installs Ruff through it and seeds a demo
``src_demo`` tree carrying fixable ``F401`` and ``I001`` findings -- before
gathering, so the bare ``ruff check`` command runs against a real binary over real
sources and reports those diagnostics instead of an empty array, never exiting
127 or reporting an ``E902``. The tree is kept separate from the ``src`` tree the
read-only check gate reads, because Ruff's default rules already flag ``I001``.

Adjust ``PATHS`` for the source tree on your targets.

Run it with::

    uv run python examples/modules/ruff/ruff_check_issues.py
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
    RuffCheckIssues,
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

PATHS = ("src_demo",)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install uv and Ruff on every host first, so ``ruff check`` runs against
        # a real binary instead of exiting 127 (see provision_ruff.py).
        print("\n== Provisioning ruff (provision_ruff.py) ==")
        await provision_ruff(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        diagnostics = await gather_fact(hosts, RuffCheckIssues, PATHS)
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
        print(f"== {host.name}: RuffCheckIssues ==")
        print(json.dumps(diagnostics[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
