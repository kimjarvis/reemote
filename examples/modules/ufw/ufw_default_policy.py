# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set ufw's default routed policy on real Ubuntu hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is flagged ``sudo=True``: ufw mutations need
   root, so the commands ride under sudo.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``ufw.default_policy`` validates the direction (``incoming``/``outgoing``/
``routed``) and the policy word (``allow``/``deny``/``reject``), reads the
``UfwStatus`` fact and yields ``ufw default <policy> <direction>`` only
when that direction's current default differs. The target here is
``routed`` -- the forwarded-traffic default a non-router host can safely
deny. ``incoming`` is deliberately left alone: denying incoming without
first allowing SSH would lock the deploy out of its own hosts.

**This example is compile-checked by the test suite, not executed
against the shared demo hosts**: changing a live firewall's default
policy is an operator decision, not a demo side effect. Run it only
against hosts whose intended policy you have verified.

The deploy yields the same policy request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first ``ufw default``
and reports the routed policy is already deny.

ufw ships only in the Debian/Ubuntu archives -- the demo RedHat hosts have no
``ufw`` binary at all, which is why this deploy targets the ``"Ubuntu"``
family: anywhere else every request would fail on ``command not found``.

Every request carries ``when=is_ubuntu``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"Ubuntu"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_ubuntu]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

The demo Ubuntu host may already ship ufw, so the deploy first ensures it via
``apt.packages`` under ``sudo=True`` (idempotent: a no-op once the package is
installed). Installing ufw does not activate it, so the install step is
safe; the default-policy change below remains compile-checked, not executed.

Run it with::

    uv run python examples/modules/ufw/ufw_default_policy.py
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    ufw,
    validate_inventory,
)


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ufw is the
    reason for the guard: outside the ``"Ubuntu"`` family there is no
    ``ufw`` binary to install or run, so the driver skips every request
    rather than failing on ``command not found``.
    """
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Deny routed traffic by default, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ufw default needs root, so every request is flagged ``sudo=True``.
    """
    # ufw ships in Ubuntu's main archive: ensure the package first
    # (idempotent; the exit-masked ufw facts tolerate its absence in prepare).
    yield op(
        apt.packages,
        name="Install ufw",
        packages=("ufw",),
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        ufw.default_policy,
        name="Deny routed traffic by default",
        direction="routed",
        policy="deny",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        ufw.default_policy,
        name="Deny routed traffic by default (again)",
        direction="routed",
        policy="deny",
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())