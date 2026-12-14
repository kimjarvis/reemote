# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: reset ufw to installation defaults on real Ubuntu and Alpine hosts, then rebuild.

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

``ufw.reset`` is deliberately **stateless**: a reset does not map to a
persistent desired state, so it reads no fact, always plans as a change
and always yields ``ufw --force reset`` (the ``--force`` skips ufw's
interactive confirmation). The real command backs up the current rules,
deletes every user rule, restores the installation default policies and
disables the firewall. Unlike the idempotent ufw operations there is no
"already in state" second pass -- yielding it twice would reset twice,
so the deploy yields it exactly once.

The other scripts in this directory assume ufw is already present on their
hosts; they do not provision it. Run ``provision_ufw.py --inventory
inventory.json --present True`` first to install ufw (through apt on Ubuntu and
apk on Alpine), then run this example.

A reset is destructive, so the script rebuilds exactly what it wiped:
``main`` snapshots every piece of ufw state the reset would discard --
the ``UfwStatus`` active flag, the stored ``UfwRules`` ruleset, the three
default policies of ``/etc/default/ufw`` and the ``LOGLEVEL`` of
``/etc/ufw/ufw.conf`` -- *before* the reset. A
restore pass driven from a ``finally`` replays that baseline: re-add each
captured rule, re-assert the captured logging level and default policies,
and re-enable the firewall only when it was originally active. Every
request is fact-gated (the rule add is a no-op when the rule is already
present, the enable when the firewall is already up), so replaying onto a
host the reset never actually disrupted (the demo hosts run ufw without
the firewall active) plans no change rather than churning the ruleset.
Even an interrupted demo therefore hands the host back its original
firewall configuration.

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

    uv run python examples/modules/ufw/ufw_reset.py --inventory inventory.json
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

# ``ufw --force reset`` restores the installation default policies (the
# ``DEFAULT_*`` lines of /etc/default/ufw) and the LOGLEVEL of
# /etc/ufw/ufw.conf, so a faithful rebuild captures both files. The
# ``DROP``/``ACCEPT``/``REJECT`` tokens map onto the operation's
# ``deny``/``allow``/``reject`` vocabulary.
POLICY_FILE = "/etc/default/ufw"
LEVEL_FILE = "/etc/ufw/ufw.conf"
_POLICY_WORDS = {"ACCEPT": "allow", "DROP": "deny", "REJECT": "reject"}
_LEVEL_WORDS = frozenset({"off", "low", "medium", "high", "full"})
# The three ``ufw default`` directions and the ``DEFAULT_*`` token each is
# stored under.
_POLICY_KEYS = {
    "incoming": "DEFAULT_INPUT_POLICY",
    "outgoing": "DEFAULT_OUTPUT_POLICY",
    "routed": "DEFAULT_FORWARD_POLICY",
}

# Each host's full ufw state, snapshotted before the reset. Filled by
# ``main``; ``restore_deploy`` reads only these static
# snapshots, so its two phases agree, and offline they are empty -- the
# restore builds nothing.
ORIGINAL_ACTIVE: dict[str, bool] = {}
ORIGINAL_RULES: dict[str, tuple] = {}
ORIGINAL_POLICIES: dict[str, dict] = {}
ORIGINAL_LOGLEVEL: dict[str, str] = {}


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


def _parse_config(stdout: str) -> tuple[dict, str | None]:
    """Read the ``DEFAULT_*_POLICY`` words and the ``LOGLEVEL`` from a dump.

    Returns ``(policies, loglevel)``: a ``direction -> word`` mapping for
    every recognized policy token, and the logging level word when it is a
    recognized one. Unrecognized lines are dropped so the restore never
    feeds an invalid word to an operation.
    """
    policies: dict[str, str] = {}
    loglevel: str | None = None
    for line in stdout.splitlines():
        head, _, value = line.partition("=")
        head = head.strip()
        token = value.strip().strip("'\"")
        if head in _POLICY_KEYS:
            word = _POLICY_WORDS.get(token.upper())
            if word is not None:
                policies[_POLICY_KEYS[head]] = word
        elif head == "LOGLEVEL" and token.lower() in _LEVEL_WORDS:
            loglevel = token.lower()
    return policies, loglevel


async def probe_config(hosts: list[Host]) -> None:
    """Capture the default policies and logging level the reset would wipe.

    Two ``grep`` reads (the policy file and the conf file) in one shell; the
    trailing ``true`` keeps it green when a file is absent, and ``Shell``
    reports the exit status as data. The ``sudo -n`` retries cover the
    root-only conf file on Ubuntu and the ``doas -n`` retries cover it on
    Alpine, which ships no sudo.
    """
    results = await gather_action(
        hosts,
        Shell,
        command=(
            f"{{ grep -E '^DEFAULT_(INPUT|OUTPUT|FORWARD)_POLICY' {POLICY_FILE} "
            f"|| sudo -n grep -E '^DEFAULT_(INPUT|OUTPUT|FORWARD)_POLICY' {POLICY_FILE} "
            f"|| doas -n grep -E '^DEFAULT_(INPUT|OUTPUT|FORWARD)_POLICY' {POLICY_FILE}; }} "
            f"2>/dev/null; {{ grep -E '^LOGLEVEL' {LEVEL_FILE} "
            f"|| sudo -n grep -E '^LOGLEVEL' {LEVEL_FILE} "
            f"|| doas -n grep -E '^LOGLEVEL' {LEVEL_FILE}; }} 2>/dev/null; true"
        ),
    )
    for name, result in results.items():
        policies, loglevel = _parse_config(result["stdout"])
        if policies:
            ORIGINAL_POLICIES[name] = policies
        if loglevel is not None:
            ORIGINAL_LOGLEVEL[name] = loglevel


def _rule_kwargs(rule: dict) -> dict:
    """Project a captured ``UfwRule`` onto ``ufw.rule`` add kwargs.

    A rule parsed with an empty ``protocol`` or an ``app`` profile has no
    port spelling, so the empty protocol is dropped (a bare port rule) and
    an application profile is passed whole; route rows (direction ``FWD``)
    and rules the projection cannot represent (a profile with extra ports)
    are left to raw-shell territory and skipped by the caller.
    """
    if rule["direction"] == "FWD" or rule["app"]:
        return {}
    kwargs: dict = {
        "port": rule["port"],
        "action": rule["action"].lower(),
        "direction": rule["direction"].lower(),
    }
    if rule["protocol"]:
        kwargs["protocol"] = rule["protocol"]
    if rule["from_addr"] not in ("", "Anywhere"):
        kwargs["from_ip"] = rule["from_addr"]
    if rule["to_addr"] not in ("", "Anywhere"):
        kwargs["to_ip"] = rule["to_addr"]
    if rule["interface"]:
        kwargs["interface"] = rule["interface"]
    if rule["log"]:
        kwargs["log"] = True
    if rule["comment"]:
        kwargs["comment"] = rule["comment"]
    return kwargs


def deploy(host: Host) -> Generator[OperationRequest]:
    """Reset the firewall to installation defaults, once.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ufw reset needs root, so the request elevates with the family's tool:
    ``sudo`` on Ubuntu, passwordless ``doas`` on Alpine.
    """
    yield op(
        ufw.reset,
        name="Reset ufw to installation defaults",
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Rebuild the ufw state the snapshot recorded, undoing the reset.

    Branches only on the ``ORIGINAL_*`` snapshots, so the restore pass stays
    deterministic across its phases. Re-add each captured rule (the
    ``ufw.rule`` add is fact-gated, so a rule the reset left in place
    plans no change), re-assert the captured logging level and default
    policies, then return the firewall to its original active state last --
    so an originally-active firewall comes back up with its ruleset
    already rebuilt. A host with no snapshot (or an unsupported host, via
    ``when``) builds nothing.
    """
    for rule in ORIGINAL_RULES.get(host.name, ()):
        kwargs = _rule_kwargs(rule)
        if not kwargs:
            continue
        yield op(
            ufw.rule,
            name=f"Rebuild rule on {kwargs['port']}",
            present=True,
            when=is_supported,
            **kwargs,
            **privilege_kwargs(host.family),
        )
    loglevel = ORIGINAL_LOGLEVEL.get(host.name)
    if loglevel is not None:
        yield op(
            ufw.logging,
            name=f"Restore logging level to {loglevel}",
            level=loglevel,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    policies = ORIGINAL_POLICIES.get(host.name)
    if policies is not None:
        for direction in ("incoming", "outgoing", "routed"):
            word = policies.get(direction)
            if word is not None:
                yield op(
                    ufw.default_policy,
                    name=f"Restore {direction} default to {word}",
                    direction=direction,
                    policy=word,
                    when=is_supported,
                    **privilege_kwargs(host.family),
                )
    active = ORIGINAL_ACTIVE.get(host.name)
    if active is True:
        yield op(
            ufw.state,
            name="Return ufw to active",
            enabled=True,
            when=is_supported,
            **privilege_kwargs(host.family),
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize the supported hosts up front so the capture can read
        # their state through the inventory's own connections (closed
        # below), before the reset wipes it.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")

        # Snapshot the full state now that ufw is provisioned -- before the
        # reset discards it. The restore replays exactly this baseline.
        status_by_host = await gather_fact(hosts, UfwStatus)
        ORIGINAL_ACTIVE.update(
            {name: bool(info["active"]) for name, info in status_by_host.items()}
        )
        rules_by_host = await gather_fact(hosts, UfwRules)
        for name, rules in rules_by_host.items():
            ORIGINAL_RULES[name] = tuple(rules)
        await probe_config(hosts)
        restore_needed = bool(ORIGINAL_ACTIVE)
        print("\n== Original ufw state (captured for the restore pass) ==")
        print(
            json.dumps(
                {
                    "active": {name: bool(a) for name, a in ORIGINAL_ACTIVE.items()},
                    "rules": {name: len(r) for name, r in ORIGINAL_RULES.items()},
                    "policies": ORIGINAL_POLICIES,
                    "logging": ORIGINAL_LOGLEVEL,
                },
            )
        )

        # --dry: prepare phase only. The plan shows the reset as a change on
        # every host (it is stateless); no command that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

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
        # The undo pass runs even when the reset failed midway -- whatever
        # the snapshot recorded is rebuilt regardless.
        if restore_needed and not args.check:
            print("\n== Restore pass (rebuild the pre-reset state) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the ruleset wiped, so it must exit
                # non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
