# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Clear leftover ``ufw-*`` chains off the demo hosts after the ufw examples.

This is a *usage* example, not part of the library. It is the boundary teardown of
``examples/modules/ufw/`` -- the directory whose scripts are each self-undoing, so it
has no provisioner and, until now, no teardown either.

The reason it needs one is a specific failure mode: **``ufw --force enable`` is not
self-cleaning.** ufw restores its ruleset chain by chain, and on a kernel that
cannot load the ``xt_*`` matches those rule files use the restore dies part-way with
``RULE_APPEND failed (No such file or directory)``. By then the chains are already
created -- and even where the restore finishes, ``ufw disable`` (which every
script's restore pass runs, and which does bring ``ufw status`` back to
``inactive``) deactivates the unit and flushes rules but never deletes the user
chains a restore made. So the host is left carrying chains, and on a partial
restore their jump rules too, while reporting no firewall at all. That state is
invisible to the facts the examples read and to ``ufw status``, and it is above
the pre-run baseline.

:data:`CHAIN_SWEEP_COMMAND` and :func:`sweep_chains` therefore live here as the
directory's one teardown, and ``ufw_state.py`` imports them into its own undo pass:
a demo that creates chains deletes them before it exits. Running this file on its
own is how chains left by an aborted or interrupted run get cleared, and it is what
the sweep does at the directory boundary, where it also catches state no script in
the directory created.

One guarded elevated ``Shell`` action therefore walks the four tables ufw writes
into, for both address families, on every host in the family the directory
mutates:

    ufw --force disable                             # only when the unit is active
    <iptables|ip6tables> -t <table> -D <jump rule>  # the rules that reference ufw chains
    <iptables|ip6tables> -t <table> -F/-X <chain>   # each ``ufw``-prefixed user chain

and then counts what is left, printing a ``RESIDUE`` line per table that still
carries one. Nothing else is touched: the built-in chains, their ``ACCEPT``
policies and the ``DOCKER``/``KUBE``/netavark chains other directories own are
never flushed or deleted, so the sweep cannot lock itself out -- and a host with
no ufw chains (the normal case, and every re-run) walks the same command and
changes nothing.

The packages deliberately stay. ``ufw`` and ``epel-release`` are what each script's
own idempotent install pass puts there, but a disabled ufw carries no rules, no
chains and no service state, and no other firewall directory's teardown erases the
package it installed either -- ``apt``/``dnf`` removals are the class of change that
is worth making only when the transaction is scoped and proven. Erasing an RPM that
a later directory may assume is present is the risk this teardown refuses.

The module is runnable on its own::

    uv run python examples/modules/ufw/deprovision_ufw.py
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    gather_action,
    validate_inventory,
)

# The families the directory's operation scripts mutate: ``state``, ``reset`` and
# ``rule`` are guarded ``when=is_redhat``, and the two Ubuntu-route scripts install
# ufw from the main archive but never enable it. Only those hosts can be left
# holding chains, so only those hosts are contacted -- the Alpine hosts, which have
# no ufw at all, are never connected to.
UFW_FAMILIES = ("RedHat",)

# The sweep, as one guarded shell string (see the module docstring). Every half
# first tests that it applies: the disable only runs on an active firewall, each
# binary only when it exists, and each chain list is simply empty on a host that
# never had one. Deletion order is the one x_tables requires -- a chain cannot be
# removed while a rule jumps to it, nor while it holds rules -- and each of those
# best-effort steps is masked with ``|| true``, because the count at the end is the
# real verdict. Jump rules are re-read from ``-S`` and replayed as ``-D``, the same
# spelling ``ufw delete`` relies on rather than a shifting rule number.
CHAIN_SWEEP_COMMAND = (
    "sh -c 'set -e; "
    "if command -v ufw >/dev/null 2>&1 && "
    "ufw status 2>/dev/null | grep -q \"Status: active\"; then ufw --force disable; fi; "
    "for B in iptables ip6tables; do "
    "command -v \"$B\" >/dev/null 2>&1 || continue; "
    "for T in filter nat mangle raw; do "
    "if [ \"$T\" = filter ]; then A=; else A=\"-t $T\"; fi; "
    "$B $A -S 2>/dev/null | grep \" -j ufw\" | sed \"s/^-A /-D /\" | "
    "while read -r L; do $B $A $L 2>/dev/null || true; done; "
    "$B $A -S 2>/dev/null | grep \"^-N ufw\" | "
    "while read -r N C; do $B $A -F \"$C\" 2>/dev/null || true; "
    "$B $A -X \"$C\" 2>/dev/null || true; done; "
    "R=$($B $A -S 2>/dev/null | grep -c \"^-N ufw\" || true); "
    "if [ \"$R\" != 0 ]; then echo \"RESIDUE $B $T $R\"; fi; "
    "done; done; true'"
)


async def sweep_chains(entries: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Run the sweep over ``entries`` and return the tables that still hold chains.

    Fresh ``Host`` objects per call, every connection closed in the ``finally`` so
    the teardown never leaks a session. An action's exit status is data, so a
    non-zero result is raised as a ``CommandError`` naming the host; an
    unreachable host or a rejected credential raises ``HostConnectionError`` /
    ``PrivilegeError`` from the fan-out itself. Each surviving ``RESIDUE`` line --
    the binary, the table and the count this sweep could not clear -- is collected
    per host, and a host that printed none is simply absent from the result.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=CHAIN_SWEEP_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    residue: dict[str, list[str]] = {}
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, CHAIN_SWEEP_COMMAND, result["exit_status"], result["stderr"]
            )
        for line in (result["stdout"] or "").splitlines():
            if line.startswith("RESIDUE "):
                residue.setdefault(name, []).append(line.removeprefix("RESIDUE ").strip())
    return residue


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    entries = [entry for entry in inventory if entry.get("family") in UFW_FAMILIES]
    if not entries:
        print("\n== No host in the 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Sweeping ufw chains on: {', '.join(entry['host'] for entry in entries)} ==")
    try:
        residue = await sweep_chains(entries)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if residue:
        detail = "; ".join(
            f"{name}: {', '.join(sorted(lines))}" for name, lines in sorted(residue.items())
        )
        print(f"\nERROR: ufw chains remain after the sweep -- {detail}", file=sys.stderr)
        raise SystemExit(1)

    print(
        "== ufw disabled and no ufw-* chains left (packages kept; "
        "host back to its pre-demo state) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
