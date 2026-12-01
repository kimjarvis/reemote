# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enable ufw on real RedHat hosts, then undo the activation.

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

``ufw.state`` reads the ``UfwStatus`` fact and yields ``ufw --force
enable`` only when the firewall is currently inactive (the ``--force``
skips ufw's interactive "may disrupt existing ssh connections" prompt);
``enabled=False`` yields ``ufw disable`` only when it is active. Enabling
also turns the ufw service on at boot.

The deploy yields the same state request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first enable and
reports ufw is already active.

The demo hosts ship without ufw (EPEL-only on RHEL-family), so ``main``
first drives a small idempotent *install deploy* (``dnf.packages`` for
``epel-release`` and ``ufw`` under ``sudo=True``) to provision the tool.
Installing the ufw package does not activate it, so the install is not a
demo mutation and needs no undo.

Enabling a firewall with the deny-incoming default would lock the demo
out of a live host, so the demo deploy opens an SSH allow rule (the
``ufw.rule`` lockout guard) *before* the enable requests. The script then
hands the host back exactly how it found it: ``main`` reads the
``UfwStatus`` active flag and the stored ``UfwRules`` ruleset *after* the
install and *before* the demo, and a restore pass driven from a
``finally`` acts on those snapshots -- re-disabling the firewall when it
was originally inactive (the mirror of ``ufw --force enable``) and
deleting the guard rule the demo added when it was not already present.
Because the demo hosts run ufw without the firewall active, both the
enable and the rule changes remain effectively no-ops against the (broken)
RHEL ufw backend, so the shared hosts are never actually shut; the undo
pattern is what keeps the example safe to run alongside the others. Even
an interrupted demo therefore returns the host to its original state.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

Run it with::

    uv run python examples/modules/ufw/ufw_state.py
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
    UfwRules,
    UfwStatus,
    dnf,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    ufw,
    validate_inventory,
)

# The lockout guard opened before the enable and removed on the way out.
SSH_GUARD = {"port": 22, "protocol": "tcp", "comment": "ufw_state ssh guard"}


def _port_token(port: int | str | tuple) -> str:
    """Render a demo port argument as ufw prints it back in a rule row."""
    if isinstance(port, tuple):
        return ",".join(str(item) for item in port)
    return str(port)


def rule_identity(
    action: str, direction: str, port: str, protocol: str, from_addr: str
) -> frozenset:
    """The delete-matched identity of a rule, as a hashable frozenset.

    The fields ``ufw.rule``'s ``present=False`` matches on (the comment and
    the ``number``/``v6`` position/family are not part of it), so a
    captured row and the guard rule that would add it agree.
    """
    return frozenset(
        (
            ("action", action),
            ("direction", direction),
            ("port", port),
            ("protocol", protocol),
            ("from_addr", from_addr),
        )
    )


def guard_identity() -> frozenset:
    """The identity signature of the SSH guard rule."""
    return rule_identity(
        "ALLOW", "IN", _port_token(SSH_GUARD["port"]), SSH_GUARD["protocol"], "Anywhere"
    )


def captured_identity(rule: dict) -> frozenset:
    """The identity signature of one parsed ``UfwRules`` row."""
    return rule_identity(
        rule["action"], rule["direction"], rule["port"], rule["protocol"], rule["from_addr"]
    )


# Each host's firewalld-independent ufw state, read *after* the install
# run and *before* the demo: the ``UfwStatus`` active flag (was the
# firewall already up?) and the stored ``UfwRules`` signatures (did it
# already allow SSH?). Both are filled by ``main``; ``restore_deploy``
# reads only these static snapshots, so its two phases agree, and offline
# they are empty -- the restore builds nothing.
ORIGINAL_ACTIVE: dict[str, bool] = {}
ORIGINAL_RULES: dict[str, frozenset] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def install(host: Host) -> Generator[OperationRequest]:
    """Install the EPEL repository and ufw the deploy needs.

    Branch-free and idempotent: an already-installed package plans and
    applies as no change. Installing ufw does not activate it, so this
    leaves the firewall's state and ruleset untouched.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=("epel-release",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install ufw",
        packages=("ufw",),
        sudo=True,
        when=is_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Open the SSH guard, then enable the firewall -- twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The SSH allow rule comes first: enabling a deny-incoming firewall with
    no SSH rule would lock the deploy out of the host. The two state
    requests carry the same arguments, so the apply phase reports the
    second as a no-op once the first enable is visible in the per-step
    fact cache. ufw mutations need root, so every request is flagged
    ``sudo=True``.
    """
    yield op(
        ufw.rule,
        name="Allow SSH before enabling",
        port=SSH_GUARD["port"],
        protocol=SSH_GUARD["protocol"],
        comment=SSH_GUARD["comment"],
        sudo=True,
        when=is_redhat,
    )
    yield op(
        ufw.state,
        name="Ensure ufw is enabled",
        enabled=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        ufw.state,
        name="Ensure ufw is enabled (again)",
        enabled=True,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_ACTIVE``/``ORIGINAL_RULES`` -- the
    pre-demo snapshots -- so the restore pass stays deterministic across
    its phases. A firewall the host was not already running is disabled
    again (the ``enabled=False`` mirror of the demo's enable); the SSH
    guard the demo opened is deleted when the host did not already allow
    SSH. Both are fact-gated, so an already-disabled firewall or an
    already-absent rule plans a no-op rather than a failing command. The
    order matters only for a genuinely live firewall: the rule is removed
    after the disable so the port stays open while the firewall is still
    up. A host never captured (or a non-RedHat host, via ``when``) builds
    nothing.
    """
    snapshot = ORIGINAL_RULES.get(host.name)
    if snapshot is not None and guard_identity() not in snapshot:
        yield op(
            ufw.rule,
            name="Remove the SSH guard rule",
            port=SSH_GUARD["port"],
            protocol=SSH_GUARD["protocol"],
            present=False,
            sudo=True,
            when=is_redhat,
        )
    active = ORIGINAL_ACTIVE.get(host.name)
    if active is False:
        yield op(
            ufw.state,
            name="Return ufw to inactive",
            enabled=False,
            sudo=True,
            when=is_redhat,
        )


async def main() -> None:
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize the RedHat hosts up front so the capture can read
        # their state through the inventory's own connections (closed
        # below), before the demo mutates it.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")

        # Prerequisite run: install the EPEL repo and ufw (idempotent,
        # sudo=True). Installing leaves the firewall inactive and its
        # ruleset untouched, so nothing here needs undoing.
        await run(inventory, install)

        # Capture the active flag and the stored ruleset now that ufw is
        # installed -- before the demo enables or opens anything. The
        # restore re-disables exactly a firewall that was down here and
        # deletes the guard only when it was absent.
        status_by_host = await gather_fact(hosts, UfwStatus)
        ORIGINAL_ACTIVE.update(
            {name: bool(info["active"]) for name, info in status_by_host.items()}
        )
        rules_by_host = await gather_fact(hosts, UfwRules)
        for name, rules in rules_by_host.items():
            ORIGINAL_RULES[name] = frozenset(captured_identity(rule) for rule in rules)
        restore_needed = bool(ORIGINAL_ACTIVE)
        print("\n== Original ufw state (captured for the restore pass) ==")
        print(json.dumps({name: active for name, active in ORIGINAL_ACTIVE.items()}))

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
    finally:
        # Close the capture connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))
        # The undo pass runs even when the demo failed midway -- a
        # half-enabled firewall and its guard rule are still handed back.
        if restore_needed:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the firewall enabled, so it must
                # exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
