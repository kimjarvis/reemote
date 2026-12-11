# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``fail2ban`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.fail2ban`; this script is the runnable artifact -- a plain
``main()`` with no shared runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``fail2ban`` role mapping (``bantime``, ``ignoreip``, ``configuration``,
   ``action_configurations`` and the rest of the
   :class:`~reemote.roles.fail2ban.Fail2banVars` fields) is bound under the
   bare field names. A rejected value -- a ``bantime`` of ``0``, a
   ``loglevel`` outside the assert sets -- raises here, before any host is
   contacted, which is what the role's ``assert.yml`` playbook did.
3. Build the deploy -- ``fail2ban(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver: the default sender is read from each host through a
   ``fact(HostFqdn)`` barrier *inside* the body, and the handler is a
   ``checkpoint`` barrier, not a separate ``run()`` call. ``run_waves`` owns
   the host connections and closes them itself.

The program then runs the deploy twice: a ``dry=True`` preview first, then the
real apply, printing ``report.tree()`` after each. With default variables the
preview parks on the fqdn barrier (``barrier: HostFqdn → unknown until run``)
and applies nothing; set ``sender`` in the inventory's ``fail2ban`` mapping and
the preview plans the whole request wave instead. Convergence is what the
apply is measured against: re-run it against a host the role already served
and every line reports ``no change`` -- the ini files are content-idempotent,
the paired mode requests find 0640 already set, the service task finds
fail2ban active and enabled, and the checkpoint notifies nobody, so there is
no handler wave at all. The offline suite pins that rerun for both families.

The role targets the ``"Ubuntu"`` and ``"RedHat"`` families: an Ubuntu host
gets the apt branch, a RedHat host the dnf branch with the
``fail2ban-firewalld`` integration. Hosts outside both families -- Alpine,
say -- emit nothing at all: the family guard is the body's opening ``if``, so
such a host returns before its first ``yield`` and appears in no wave.

**The shipped ``inventory.json`` is live-demo data:** running this program
against it installs and configures fail2ban on those machines. Nothing is
torn down afterwards -- fail2ban is left running and enabled on boot, which is
the state the demo hosts' security posture expects; the ban actions it installs
are the distro defaults.

Run it with::

    uv run python examples/roles/fail2ban.py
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
from reemote.roles import Fail2banVars, fail2ban


async def main() -> None:
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's fail2ban role mappings over the model's defaults. The
        # shipped inventory carries no ``fail2ban`` mapping, so every value
        # here is ``defaults/main.yml`` as it was migrated -- bantime 600,
        # loglevel INFO, the localhost ignore pair. A call-site channel exists
        # too: ``resolve_vars(..., overrides={"bantime": 3600})`` wins over the
        # inventory for every host, under the same bare field names.
        vars_set = resolve_vars(Fail2banVars, "fail2ban", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = fail2ban(vars_set)

        # Dry preview. With the default sender each body parks on the
        # HostFqdn barrier -- the fqdn is gathered over SSH (read-only) so the
        # plan reflects the real host -- and nothing is applied.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: install, the ini writes and their mode pairs, the auth-log
        # file, the service state, then the checkpoint -- and the restart
        # handler only on the hosts whose checkpoint reported a change.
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
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Every host-level failure is a typed error whose message names the
        # host and the failing command: print it, no traceback, exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
