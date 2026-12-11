# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``logrotate`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.logrotate`; this script is the runnable artifact -- a plain
``main()`` with no shared runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``logrotate`` role mapping (``frequency``, ``keep``, ``compress``, the
   ``user``/``group`` pair, the two service keys and each
   ``entries`` item) is bound under the bare field names. A rejected value -- a
   ``frequency`` of ``yearly``, an entry with both ``path`` and ``paths`` --
   raises here, before any host is contacted, which is what the role's
   ``assert.yml`` playbook did.
3. Build the deploy -- ``logrotate(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver. The body holds no barrier at all: the role ships no
   handlers and reads nothing between its tasks, so the deploy is one request
   wave and ``run_waves`` simply applies it, each request before the next is
   pulled. ``run_waves`` owns the host connections and closes them itself.

The program then runs the deploy twice: a ``dry=True`` preview first, then the
real apply, printing ``report.tree()`` after each. Because there is no barrier,
the preview is not one wave deep but the whole thing -- it plans the package
install, the rendered ``/etc/logrotate.conf`` and the unit requests, and applies
nothing. Convergence is what the apply is measured against: re-run it against a
host the role already served and every line reports ``no change`` -- the package
is installed, the config is byte-identical to the render, the timer is active
and enabled, and the hourly drop-in is already written or already absent. The
offline suite pins that rerun and both trees.

The role targets the ``"Ubuntu"``, ``"RedHat"`` and ``"Alpine"`` families: the
package install follows the family (apt, dnf, apk) and only Ubuntu manages the
``logrotate.timer`` unit, since the other two rotate from cron. Every family the
inventory admits is a target here, so no host is skipped by the guard.

**The shipped ``inventory.json`` is live-demo data:** running this program
against it installs logrotate and rewrites ``/etc/logrotate.conf`` on those
machines -- on Ubuntu also starting and enabling ``logrotate.timer``. That is
the state a rotation-managed host is expected to be in, and nothing is torn
down afterwards; the file it writes is what the distro package ships with the
role's own defaults substituted.

Installing and running
----------------------

The role renders both configuration files control-side with Jinja2, so it needs
the template extra::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/logrotate.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import LogrotateVars, logrotate


async def main() -> None:
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's logrotate role mappings over the model's defaults. The
        # shipped inventory carries no ``logrotate`` mapping, so every value
        # here is ``defaults/main.yml`` as migrated -- weekly, rotate 4,
        # compress on, ``su root root``. Managed drop-ins are declared per host
        # in that mapping, e.g. ``{"entries": [{"name": "nginx",
        # "path": "/var/log/nginx/*.log", "keep": 12}]}``; a call-site channel
        # exists too, ``resolve_vars(..., overrides={"frequency": "daily"})``,
        # which wins over the inventory for every host.
        vars_set = resolve_vars(LogrotateVars, "logrotate", inventory)
        # The role's whole task list: one per-host generator. A plain
        # (non-async) factory, so it is called, not awaited.
        deploy = logrotate(vars_set)

        # Dry preview. No barrier sits in the body, so the one-wave preview is
        # the complete plan: every request is materialized and reported, and
        # nothing is applied to any host.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, the whole wave) ==")
        print(report.tree())

        # Real run: the package, the global conf, one request per managed
        # drop-in and per removal, then the timer's state and its hourly
        # drop-in -- all in the single wave, in the role's task order.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; the
        # message names the offending entry, and no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable -- pydantic's ValidationError is a
        # ValueError, and ``resolve_vars`` wraps unknown keys in a
        # RoleVarsError. Each fails before the first connection, so nothing is
        # half-applied. An ImportError of jinja2 is not caught here: the
        # ``reemote[templates]`` extra is a setup problem, not a run failure.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Every host-level failure is a typed error whose message names the
        # host and the failing command: print it, no traceback, exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
