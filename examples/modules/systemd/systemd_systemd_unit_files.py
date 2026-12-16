# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd.SystemdUnitFiles`` fact on the systemd hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it with ``validate_inventory``.
2. Materialize each entry into a plain ``Host`` and keep only the supported
   hosts -- ``gather_fact`` has no ``when`` guard, so hosts outside
   ``SUPPORTED_FAMILIES`` (``"Ubuntu"`` and ``"RedHat"``, imported from
   ``provision_systemd.py``), such as the OpenRC ``alpine`` host (which has no
   ``systemctl``), are filtered out of the host list before gathering rather
   than failing on a missing binary.
3. Gather ``SystemdUnitFiles`` on every remaining host at once with
   ``gather_fact``, then print each host's unit-file map with ``json.dumps``.
   Beyond the default system-scope table, the script exercises the ``user_mode``
   and ``global_scope`` scopes and the named-user manager scopes:
   ``user_mode=True`` with ``user_name`` (with and without ``machine=".host"``),
   and the system manager's user-session view (``machine=".host"`` with
   ``user_name``, and ``user_name`` alone). Machine-only scopes without
   ``user_name`` are not gathered because an unprivileged fact read cannot
   authenticate the system-manager form and the user-manager form is
   host-dependent. A fixed selection of units is printed from each scoped map.

``SystemdUnitFiles`` is a reemote original: it runs
``systemctl list-unit-files --no-legend --no-pager`` and maps each unit file to
a ``SystemdUnitFile`` entry (``{state, preset}``). Unlike ``SystemdEnabled``
(which collapses to a bool) it keeps the raw boot-time state, so ``masked``,
``static``, ``generated`` and ``transient`` stay distinguishable, and the
preset policy column is preserved (``""`` when the row carries only a state).
The footer count line is skipped. This is the fact the ``preset`` operation
reads for idempotence. ``user_mode=True``, the named-user manager scopes (with
and without ``machine=".host"``), the system manager's user-session view
(``machine=".host"`` with ``user_name`` and ``user_name`` alone), and
``global_scope=True`` (all-users unit-file configuration, which cannot be
combined with the manager scopes) read the same table in their own views;
named-user requests skip hosts whose static inventory connection data names no
login user.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this read-only fact example assumes it is present and does not
provision it or change the host.

Every host's connection is closed with ``aclose`` once the facts are gathered.

Run it with::

    uv run python examples/modules/systemd/systemd_systemd_unit_files.py --inventory inventory.json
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
    SystemdUnitFiles,
    gather_fact,
    validate_inventory,
)

# The systemd provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd import SUPPORTED_FAMILIES, inventory_parser


def is_supported(host: Host) -> bool:
    """Host-list filter: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``); hosts outside the
    supported families (such as OpenRC ``"Alpine"``, where ``systemctl`` is
    absent) are skipped.
    """
    return host.family in SUPPORTED_FAMILIES


# Units shown from each scoped map instead of dumping the whole table again.
SELECTED_UNITS = (
    "systemd-tmpfiles-setup.service",
    "systemd-tmpfiles-clean.service",
    "dbus.service",
)


def login_user(host: Host) -> str | None:
    """The inventory login user from the static connection data, or None."""
    user = host.connection.get("username") or host.connection.get("user")
    return user if isinstance(user, str) and user else None


def _select(
    files: dict[str, dict[str, str]], units: tuple[str, ...]
) -> dict[str, dict[str, str]]:
    """Keep only the named units present in one scoped unit-file map."""
    return {unit: files[unit] for unit in units if unit in files}


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        systemd_hosts = [host for host in hosts if is_supported(host)]
        skipped = [host.name for host in hosts if not is_supported(host)]
        if skipped:
            print(f"== Skipping non-systemd hosts: {', '.join(skipped)} ==")

        unit_files = await gather_fact(systemd_hosts, SystemdUnitFiles)
        unit_files_user = await gather_fact(
            systemd_hosts, SystemdUnitFiles, user_mode=True
        )
        unit_files_global = await gather_fact(
            systemd_hosts, SystemdUnitFiles, global_scope=True
        )
        scoped: dict[str, dict[str, dict[str, dict[str, str]]]] = {}
        groups: dict[str, list[Host]] = {}
        for host in systemd_hosts:
            user = login_user(host)
            if user is not None:
                groups.setdefault(user, []).append(host)
        for user, group in groups.items():
            by_machine = await gather_fact(
                group,
                SystemdUnitFiles,
                user_mode=True,
                machine=".host",
                user_name=user,
            )
            by_user = await gather_fact(
                group,
                SystemdUnitFiles,
                machine=".host",
                user_name=user,
            )
            by_user_manager = await gather_fact(
                group,
                SystemdUnitFiles,
                user_mode=True,
                user_name=user,
            )
            by_user_name = await gather_fact(
                group,
                SystemdUnitFiles,
                user_name=user,
            )
            for host in group:
                scoped.setdefault(host.name, {})["user_manager"] = _select(
                    by_machine[host.name], SELECTED_UNITS
                )
                scoped[host.name]["user_manager_user_name"] = _select(
                    by_user_manager[host.name], SELECTED_UNITS
                )
                scoped[host.name]["system_manager_user_session"] = _select(
                    by_user[host.name], SELECTED_UNITS
                )
                scoped[host.name]["system_manager_user_name"] = _select(
                    by_user_name[host.name], SELECTED_UNITS
                )
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in systemd_hosts:
        print(f"== {host.name}: systemd.SystemdUnitFiles ==")
        print(json.dumps(unit_files[host.name], indent=2))
        print(f"== {host.name}: SystemdUnitFiles selected (user_mode=True) ==")
        print(
            json.dumps(
                _select(unit_files_user[host.name], SELECTED_UNITS),
                indent=2,
                sort_keys=True,
            )
        )
        print(f"== {host.name}: SystemdUnitFiles selected (global_scope=True) ==")
        print(
            json.dumps(
                _select(unit_files_global[host.name], SELECTED_UNITS),
                indent=2,
                sort_keys=True,
            )
        )
        print(f"== {host.name}: SystemdUnitFiles scoped (named user) ==")
        print(
            json.dumps(
                scoped.get(host.name, {}),
                indent=2,
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())