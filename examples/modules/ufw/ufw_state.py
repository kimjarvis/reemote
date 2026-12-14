# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enable ufw on real Ubuntu and Alpine hosts, then undo the activation.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by ``--inventory`` (for example
   ``inventory.json``) and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request elevates with the family's tool -- ``sudo`` on
   Ubuntu, passwordless ``doas`` on Alpine, spread from
   ``privilege_kwargs(host.family)`` -- because ufw mutations need root.
3. Run the prepare phase to get a plan, and the apply phase to execute it.
   ``--check`` stops after the plan and makes no host changes.

``ufw.state`` reads the ``UfwStatus`` fact and yields ``ufw --force
enable`` only when the firewall is currently inactive (the ``--force``
skips ufw's interactive "may disrupt existing ssh connections" prompt);
``enabled=False`` yields ``ufw disable`` only when it is active. Enabling
also turns the ufw service on at boot.

The deploy yields the same state request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first enable and
reports ufw is already active.

The other scripts in this directory assume ufw is already present on their
hosts; they do not provision it. Run ``provision_ufw.py --inventory
inventory.json --present True`` first to install ufw (through apt on Ubuntu and
apk on Alpine), then run this example.

Enabling a firewall with the deny-incoming default would lock the demo
out of a live host, so the demo deploy opens an SSH allow rule (the
``ufw.rule`` lockout guard) *before* the enable requests. The script then
hands the host back exactly how it found it: ``main`` reads the
``UfwStatus`` active flag and the stored ``UfwRules`` ruleset *before* the
demo, and a restore pass driven from a
``finally`` acts on those snapshots -- re-disabling the firewall when it
was originally inactive (the mirror of ``ufw --force enable``) and
deleting the guard rule the demo added when it was not already present.
The restore pass makes the demo safe to run alongside the others: a host
that started with ufw inactive is disabled again and the guard rule is
removed. Even an interrupted demo therefore returns the host to its
original state.

Two guards keep a kernel that cannot carry ufw from being *asked* to enable
it. A partially-applied ``ufw --force enable`` is not self-cleaning: the
restore pass runs ``ufw disable``, and ufw reports inactive, yet the user
chains it had already created stay loaded -- on a kernel that passes the probe
as well as on one that fails it, because ``ufw disable`` deactivates the unit
and flushes rules but never deletes the chains a restore created. So ``main``
first asks the booted kernel one read-only question -- can it load
``xt_conntrack``, the match every ufw rule file uses (``modprobe -n`` resolves
the module and loads nothing) -- and prints a ``== Skipped (host): reason ==``
line for each host that answers no, dropping it from the capture, demo and
restore passes so nothing is enabled or changed there. That is not a family claim: on this rig one
host's trimmed kernel can fail the probe while its sibling passes it. After the restore pass the script deletes the chains the demo made, using
its own :func:`sweep_chains` teardown, then counts
them back: a run that still finds ``ufw-*`` chains says so and exits non-zero
instead of reporting a clean hand-back. Sweeping here is what makes the demo
self-undoing like its siblings; running this script again clears chains an
interrupted run left behind.

Every request carries ``when=is_supported``, the declarative eligibility guard:
the predicate reads only **static** inventory data -- ``host.family``, set by
the ``\"family\"`` key of the inventory entry -- and is a stable module-level
function, so the prepare and apply phases reach the same skip decision. The
driver skips a rejected request without materializing it, so on hosts outside
the ``"Ubuntu"`` and ``"Alpine"`` families (including RedHat, where ufw is
unsupported and not recommended) neither the commands nor the facts behind
them run, and plan and log render the step as
``[skipped: when guard is_supported]`` in its lockstep slot. The inventory is
read from the file named by ``--inventory`` (for example ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/ufw/ufw_state.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    UfwRules,
    UfwStatus,
    format_log,
    format_plan,
    gather_action,
    gather_fact,
    op,
    run,
    ufw,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ufw import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs

# The lockout guard opened before the enable and removed on the way out.
SSH_GUARD = {"port": 22, "protocol": "tcp", "comment": "ufw_state ssh guard"}

# The one question worth asking before anything is enabled. ufw's
# rule files are legacy x_tables, so a booted kernel that cannot load the
# ``conntrack`` match cannot carry the ruleset ``ufw --force enable`` restores;
# ``modprobe -n`` only resolves the module, so the probe mutates nothing. One
# match stands in for the set -- a kernel missing it is missing them all.
UFW_RULE_PROBE = "modprobe -n xt_conntrack"

# Stand-in reason for a host that failed the probe without printing one:
# ``modprobe`` writes its ``FATAL`` line to stderr, which
# :func:`probe_rule_support` reads first, and the exit status is the verdict.
BLOCKED_REASON = (
    "the running kernel cannot load xt_conntrack, which every ufw rule file "
    "needs, so `ufw --force enable` would fail part-way and leave its chains loaded"
)

# The residue a half-applied enable keeps: the user chains ufw created before
# its rule restore failed. ``ufw disable`` deactivates the unit and flushes the
# rules it can reach, but not chains from a restore that never finished, so the
# example counts them itself. ``grep -c`` answers ``0`` for no match, hence the
# trailing ``|| true`` -- the exit status is data here, the number is the answer.
CHAIN_COUNT_COMMAND = "iptables -S 2>/dev/null | grep -c '^-N ufw' || true"

# The residue teardown: disables an active ufw and deletes every ``-j ufw`` jump
# and ``ufw-*`` user chain from the legacy IPv4 and IPv6 tables, reporting any
# chain it could not remove as a ``RESIDUE`` line. This is example residue, not
# supporting software, so it lives with the example rather than the provisioner.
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


# Each host's firewalld-independent ufw state, read *before* the demo:
# the ``UfwStatus`` active flag (was the
# firewall already up?) and the stored ``UfwRules`` signatures (did it
# already allow SSH?). Both are filled by ``main``; ``restore_deploy``
# reads only these static snapshots, so its two phases agree, and offline
# they are empty -- the restore builds nothing.
ORIGINAL_ACTIVE: dict[str, bool] = {}
ORIGINAL_RULES: dict[str, frozenset] = {}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family ufw serves.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ufw runs on
    Ubuntu and Alpine; RedHat is unsupported and not recommended, and a host
    outside the supported families has no ``ufw`` binary to run, so the driver
    skips every request rather than failing on ``command not found``.
    """
    return host.family in SUPPORTED_FAMILIES


async def _elevated_shell(
    entries: list[dict[str, Any]], command: str
) -> dict[str, Any]:
    """Fan one ``Shell`` command out over entries, elevating per family.

    ``gather_action`` forwards one escalation flag per call, so the entries are
    grouped by their static inventory family and gathered once per group:
    ``sudo=True`` on Ubuntu, passwordless ``doas=True`` on Alpine. Every group
    opens its own fresh ``Host`` objects, closed in the ``finally`` so the
    command never leaks a session.
    """
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [
            entry for entry in entries if entry.get("family") == family
        ]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results.update(
                await gather_action(
                    hosts,
                    Shell,
                    command=command,
                    **privilege_kwargs(family),
                )
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    return results


async def probe_rule_support(entries: list[dict[str, Any]]) -> dict[str, str]:
    """Ask each host's booted kernel whether it can carry ufw's rule files.

    Fans :data:`UFW_RULE_PROBE` out as an elevated ``Shell`` action -- one
    ``gather_action`` per family, ``sudo`` on Ubuntu and passwordless ``doas``
    on Alpine -- and returns the hosts that answered no, mapped to the reason.
    A question about the kernel rather than a mutation, so a non-zero exit is the
    expected answer and nothing is raised for it: each blocked host maps to the
    last non-empty line of its own stderr, falling back to :data:`BLOCKED_REASON`
    when it failed silently. Fresh ``Host`` objects, every connection closed in
    the ``finally`` so the probe never leaks a session; an unreachable host or a
    rejected credential still raises, as it does for the other
    ``gather_action`` calls here.
    """
    if not entries:
        return {}
    results = await _elevated_shell(entries, UFW_RULE_PROBE)
    blocked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] == 0:
            continue
        lines = [
            line.strip()
            for line in (result["stderr"] or "").splitlines()
            if line.strip()
        ]
        blocked[name] = lines[-1] if lines else BLOCKED_REASON
    return blocked


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: dict[str, str]
) -> list[dict[str, Any]]:
    """Return the entries the demo may drive, naming each skipped host and why.

    Each blocked host gets its own ``== Skipped (host): reason ==`` line -- the
    per-host report the ``when=is_supported`` guard cannot produce, because a family
    name cannot speak for one host's kernel -- and the survivors keep their
    inventory order. An empty ``blocked`` prints nothing and copies the inventory
    through.
    """
    if not blocked:
        return list(inventory)
    for entry in inventory:
        name = entry["host"]
        if name in blocked:
            print(f"== Skipped ({name}): {blocked[name]} ==")
    return [entry for entry in inventory if entry["host"] not in blocked]


async def count_loaded_chains(entries: list[dict[str, Any]]) -> dict[str, int]:
    """Count the ``ufw-*`` chains still loaded in each host's filter table.

    The hand-back check :func:`main` runs after its restore pass. The read is
    elevated per family (``sudo`` on Ubuntu, passwordless ``doas`` on Alpine)
    and masked to ``0``, so a host with no ``iptables`` or no ufw chains answers
    zero and plans no complaint; a non-zero ``exit_status`` from the pipeline
    itself is reported rather than treated as a count.
    """
    if not entries:
        return {}
    results = await _elevated_shell(entries, CHAIN_COUNT_COMMAND)
    counts: dict[str, int] = {}
    for name, result in results.items():
        text = (result["stdout"] or "").strip()
        counts[name] = int(text) if text.isdigit() else 0
    return counts


async def sweep_chains(entries: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Delete every ``ufw-*`` chain and jump ufw left behind on each host.

    The example-residue teardown :func:`main` runs after its restore pass.
    Fans :data:`CHAIN_SWEEP_COMMAND` out as an elevated ``Shell`` action per
    family (``sudo`` on Ubuntu, passwordless ``doas`` on Alpine), closes every
    connection in the ``finally``, and returns the hosts on which something
    could not be removed, mapped to their ``RESIDUE`` lines. A non-zero exit
    status from the sweep itself raises ``CommandError`` naming the host.
    """
    results = await _elevated_shell(entries, CHAIN_SWEEP_COMMAND)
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Open the SSH guard, then enable the firewall -- twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The SSH allow rule comes first: enabling a deny-incoming firewall with
    no SSH rule would lock the deploy out of the host. The two state
    requests carry the same arguments, so the apply phase reports the
    second as a no-op once the first enable is visible in the per-step
    fact cache. ufw mutations need root, so every request elevates with the
    family's tool: ``sudo`` on Ubuntu, passwordless ``doas`` on Alpine.
    """
    yield op(
        ufw.rule,
        name="Allow SSH before enabling",
        port=SSH_GUARD["port"],
        protocol=SSH_GUARD["protocol"],
        comment=SSH_GUARD["comment"],
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        ufw.state,
        name="Ensure ufw is enabled",
        enabled=True,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        ufw.state,
        name="Ensure ufw is enabled (again)",
        enabled=True,
        when=is_supported,
        **privilege_kwargs(host.family),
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
    up. A host never captured (or an unsupported host, via ``when``) builds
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
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    active = ORIGINAL_ACTIVE.get(host.name)
    if active is False:
        yield op(
            ufw.state,
            name="Return ufw to inactive",
            enabled=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    entries: list[dict[str, Any]] = []
    demo_entries: list[dict[str, Any]] = []
    supported_entries: list[dict[str, Any]] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Kernel probe first, so a host that cannot carry ufw's rule files is
        # never asked to: it is dropped from the capture, the demo and the
        # restore, so nothing is enabled on it and no half-filled chains are
        # created. Every supported entry stays in ``supported_entries`` so the
        # final sweep can still clear residue on a host the probe just blocked.
        supported_entries = [
            entry
            for entry in inventory
            if entry.get("family") in SUPPORTED_FAMILIES
        ]
        blocked = await probe_rule_support(supported_entries)
        entries = drop_blocked(inventory, blocked)
        demo_entries = [
            entry
            for entry in entries
            if entry.get("family") in SUPPORTED_FAMILIES
        ]

        # Materialize the supported hosts up front so the capture can read
        # their state through the inventory's own connections (closed
        # below), before the demo mutates it.
        hosts = [Host.from_inventory(entry) for entry in demo_entries]
        skipped = [entry["host"] for entry in entries if entry not in demo_entries]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")

        # Capture the active flag and the stored ruleset now that ufw is
        # provisioned -- before the demo enables or opens anything. The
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
        plans, _, _hosts = await run(entries, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(entries, deploy)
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
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(entries, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the firewall enabled, so it must
                # exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
        # The hand-back check: disabling ufw is not the same as its chains being
        # gone, because a restore leaves the chains it created behind. Delete them
        # with the directory's own teardown, then count them, and refuse to report
        # a clean run while any remain -- the same non-zero exit the failed restore
        # above takes, so a demo that errored and left state behind still reads as
        # an error to the caller.
        if supported_entries and not args.check:
            try:
                residue = await sweep_chains(supported_entries)
                counts = await count_loaded_chains(supported_entries)
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: chain check failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
            left = {name: count for name, count in counts.items() if count}
            if left or residue:
                detail = ", ".join(
                    f"{name} ({left[name]} chain(s))"
                    if name in left
                    else f"{name} ({', '.join(sorted(residue[name]))})"
                    for name in sorted(set(left) | set(residue))
                )
                print(
                    "\nERROR: ufw chains still loaded after the restore pass: "
                    f"{detail}; re-run examples/modules/ufw/ufw_state.py to clear them",
                    file=sys.stderr,
                )
                raise SystemExit(1)
            print("\n== No ufw-* chains remain (host back to its pre-demo state) ==")


if __name__ == "__main__":
    asyncio.run(main())
