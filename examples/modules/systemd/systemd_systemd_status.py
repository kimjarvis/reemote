# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd.SystemdStatus`` fact on the systemd hosts.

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
3. Gather ``SystemdStatus`` on every remaining host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out with
   ``asyncio.gather`` and returns a host-name-keyed mapping -- then print each
   host's unit map with ``json.dumps(..., indent=2)``. The script exercises the
   fact's ``services`` filter (a single unit name and a tuple of names) and its
   scope flags: ``user_mode=True`` with a tuple filter, the named user manager
   (``user_mode=True`` with ``user_name``, with and without ``machine=".host"``),
   and the system manager's user-session view (``machine=".host"`` with
   ``user_name``, and ``user_name`` alone). Machine-only scopes without
   ``user_name`` are not gathered because an unprivileged fact read cannot
   authenticate the system-manager form and the user-manager form is
   host-dependent.

``SystemdStatus`` ports the baseline's ``systemd.SystemdStatus``: it runs
``systemctl show --all --property Id --property SubState '*'`` and maps each
unit to a bool -- True when its ``SubState`` is one of ``running``, ``waiting``,
``exited``, ``listening``, ``mounted``, ``active`` or ``plugged`` (so a oneshot
that ``exited`` cleanly counts as active, while ``dead``/``failed`` do not).
The unfiltered read is followed by a ``services=`` string filter, a
``user_mode=True`` read with a tuple filter (wrapped so an unavailable user
manager bus does not fail the read), and per-login-user reads of the named
user manager (with and without ``machine=".host"``) and the system manager's
user-session view (``machine=".host"`` with ``user_name`` and ``user_name``
alone). Named-user requests skip hosts whose static inventory connection data
names no login user.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this read-only fact example assumes it is present and does not
provision it or change the host.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven by
``asyncio.run``.

Run it with::

    uv run python examples/modules/systemd/systemd_systemd_status.py --inventory inventory.json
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
    SystemdStatus,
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


# Filters used to exercise the ``services`` option: a single unit name, a
# tuple of names for the user-mode read, and one unit for the named-user scopes.
SERVICE_ONE = "systemd-journald.service"
SERVICE_FEW = ("systemd-tmpfiles-clean.service", "dbus.service")
USER_SERVICE = "systemd-tmpfiles-clean.service"


def login_user(host: Host) -> str | None:
    """The inventory login user from the static connection data, or None."""
    user = host.connection.get("username") or host.connection.get("user")
    return user if isinstance(user, str) and user else None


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

        # gather_fact fans SystemdStatus.process out across the systemd hosts
        # concurrently, so the SSH round-trips overlap. Each read below reuses
        # the same cached connections.
        status = await gather_fact(systemd_hosts, SystemdStatus)
        status_one = await gather_fact(
            systemd_hosts, SystemdStatus, services=SERVICE_ONE
        )
        status_user = await gather_fact(
            systemd_hosts, SystemdStatus, user_mode=True, services=SERVICE_FEW
        )
        scoped_status: dict[str, dict[str, dict[str, bool]]] = {}
        groups: dict[str, list[Host]] = {}
        for host in systemd_hosts:
            user = login_user(host)
            if user is not None:
                groups.setdefault(user, []).append(host)
        for user, group in groups.items():
            by_machine = await gather_fact(
                group,
                SystemdStatus,
                user_mode=True,
                machine=".host",
                user_name=user,
                services=USER_SERVICE,
            )
            by_user = await gather_fact(
                group,
                SystemdStatus,
                machine=".host",
                user_name=user,
                services=SERVICE_ONE,
            )
            by_user_manager = await gather_fact(
                group,
                SystemdStatus,
                user_mode=True,
                user_name=user,
                services=USER_SERVICE,
            )
            by_user_name = await gather_fact(
                group,
                SystemdStatus,
                user_name=user,
                services=SERVICE_ONE,
            )
            for host in group:
                scoped_status.setdefault(host.name, {})["user_manager"] = (
                    by_machine[host.name]
                )
                scoped_status[host.name]["user_manager_user_name"] = (
                    by_user_manager[host.name]
                )
                scoped_status[host.name]["system_manager_user_session"] = (
                    by_user[host.name]
                )
                scoped_status[host.name]["system_manager_user_name"] = (
                    by_user_name[host.name]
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
        print(f"== {host.name}: systemd.SystemdStatus ==")
        print(json.dumps(status[host.name], indent=2))
        print(f"== {host.name}: SystemdStatus(services={SERVICE_ONE!r}) ==")
        print(json.dumps(status_one[host.name], indent=2))
        print(
            f"== {host.name}: SystemdStatus(user_mode=True, "
            f"services={SERVICE_FEW!r}) =="
        )
        print(json.dumps(status_user[host.name], indent=2))
        print(f"== {host.name}: SystemdStatus scoped (named user) ==")
        print(
            json.dumps(
                scoped_status.get(host.name, {}),
                indent=2,
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())