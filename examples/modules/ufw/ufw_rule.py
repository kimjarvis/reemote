# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage ufw rules on real Ubuntu and Alpine hosts, then undo them.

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

``ufw.rule`` is the workhorse: it normalizes the desired rule (``port``
as an int, a ``"8000:8010"`` range or a tuple of ports for a multiport
rule; ``from_port`` for a source-port restriction; ``protocol``, ``action``
allow/deny/reject/limit, ``direction`` in/out, ``route``,
``from_ip``/``to_ip``, ``app`` profile, ``interface``/``interface_in`` and
``interface_out``, ``log``, ``comment``, ``insert`` position), reads the
``UfwRules`` fact
and yields ``ufw allow ...`` only when no matching rule exists. ufw
maintains IPv4 and IPv6 rules side by side, so one add creates both the
plain row and its ``(v6)`` twin and the operation matches either family
correctly. ``present=False`` deletes by rule *specification* -- one
``ufw delete <action> <spec>`` per matching row (never by number, which
shifts) -- and each delete removes the row together with its ``(v6)``
twin.

The deploy allows SSH first -- the lockout guard every firewall deploy
needs -- then opens HTTP/HTTPS from a trusted subnet with one multiport
rule (``port=(80, 443)``: a tuple, because request arguments must stay
hashable), allows DNS replies from high client source ports, and forwards
HTTP between explicit routed interfaces. It also covers the rest of the
operation's surface: an application-profile rule (``app="OpenSSH"`` on
Ubuntu, supplied by the ``openssh-server`` package, and ``app="SSH"`` on
Alpine, defined by the ``ufw`` package), a rate-limited and logged rule
(``action="limit"``, ``log=True``), an
inserted TCP port range (``port="8000:8010"``, ``insert=1``), an outbound
rule with an explicit destination (``direction="out"``, ``to_ip=...``), an
IPv6-source rule, and both ``deny`` and ``reject`` verdicts. The SSH
request is yielded twice: in the prepare phase (where nothing is sent)
both plan as changes, but in the apply phase the second request's fresh
per-step fact cache sees the first add and reports the rule already
exists.

The other scripts in this directory assume ufw is already present on their
hosts; they do not provision it. Run ``provision_ufw.py --inventory
inventory.json --present True`` first to install ufw (through apt on Ubuntu and
apk on Alpine), then run this example.

The script does not leave the demo rules behind: ``main`` reads the
stored ruleset through the ``UfwRules`` fact *before* the demo, and a
restore pass driven from a ``finally`` deletes
each demo rule that was not already present. Because the demo hosts run
ufw without the firewall active, the rules live as ``### tuple ###``
entries in the host's stored ruleset -- ``/etc/ufw/user.rules`` on the
Ubuntu and Alpine packaging -- which the ``UfwRules`` fact reads back even
while ``ufw status`` prints no numbered rows, so both the capture and the
delete see the real on-disk ruleset. An
already-present rule (or a rule whose delete finds nothing) plans a
no-op rather than a failing ``ufw delete``. The snapshot identity omits
the comment (mirroring ufw's comment-less delete), while an add matches
on it: on a host that already carried the same specification under a
different comment the demo can add a duplicate that the restore leaves
in place, since the snapshot already holds that identity. The demo
hosts start from clean rulesets, so an interrupted demo still hands the
host back its original firewall configuration.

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

    uv run python examples/modules/ufw/ufw_rule.py --inventory inventory.json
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
    format_log,
    format_plan,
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

# The demo ruleset, spelled as the ``ufw.rule`` kwargs so the demo deploy,
# the capture signature and the restore all agree on one identity. The SSH
# request is repeated (a distinct ``name``, identical arguments) to show the
# per-step cache reporting the second as a no-op.
DEMO_RULES = (
    {"port": 22, "protocol": "tcp", "comment": "Allow SSH inbound"},
    {
        "port": (80, 443),
        "protocol": "tcp",
        "from_ip": "192.168.0.0/24",
        "comment": "Allow HTTP/HTTPS from internal subnet",
    },
    {
        "port": 53,
        "from_port": 1024,
        "protocol": "udp",
        "comment": "Allow DNS replies from client ports",
    },
    {
        "port": 80,
        "protocol": "tcp",
        "route": True,
        "interface_in": "lo",
        "interface_out": "lo",
        "comment": "Route HTTP through explicit interfaces",
    },
    {
        # Filled in per host family by ``demo_rules``: Ubuntu's
        # openssh-server package ships the OpenSSH profile, Alpine's ufw
        # package ships SSH.
        "app": "",
        "comment": "Allow the SSH application profile",
    },
    {
        "port": 2222,
        "protocol": "tcp",
        "action": "limit",
        "log": True,
        "comment": "Rate-limit and log SSH on the alternate port",
    },
    {
        "port": "8000:8010",
        "protocol": "tcp",
        "from_ip": "10.0.0.0/8",
        "insert": 1,
        "comment": "Allow a metrics port range inserted at rule 1",
    },
    {
        "port": 53,
        "protocol": "udp",
        "direction": "out",
        "to_ip": "192.0.2.53",
        "comment": "Allow outbound DNS to an explicit resolver",
    },
    {
        "port": 443,
        "protocol": "tcp",
        "from_ip": "2001:db8::/32",
        "comment": "Allow HTTPS from the IPv6 documentation prefix",
    },
    {
        "port": 23,
        "protocol": "tcp",
        "action": "deny",
        "comment": "Deny inbound Telnet",
    },
    {
        "port": 25,
        "protocol": "tcp",
        "action": "reject",
        "comment": "Reject inbound SMTP",
    },
)


# The SSH application profile available on each family: Ubuntu's
# openssh-server package installs the OpenSSH profile, while Alpine's ufw
# package defines the SSH profile. Selected from the static inventory family
# so the prepare and apply phases agree.
APP_PROFILES = {"Ubuntu": "OpenSSH", "Alpine": "SSH"}


def demo_rules(family: str) -> tuple[dict, ...]:
    """The demo ruleset with this family's SSH application profile filled in.

    Unsupported families (the RedHat hosts the ``is_supported`` guard skips)
    still build requests so the plan shows their skipped slots; the profile
    they name is never executed.
    """
    rules = list(DEMO_RULES)
    rules[4] = {**rules[4], "app": APP_PROFILES.get(family, "OpenSSH")}
    return tuple(rules)


def _port_token(port: int | str | tuple) -> str:
    """Render a demo port argument as ufw prints it back in a rule row.

    An int ``22``, a tuple ``(80, 443)`` and a colon range ``8000:8010``
    become ``"22"``, ``"80,443"`` and ``"8000:8010"`` -- the same tokens
    ``UfwRules`` parses, so a demo rule and the captured row for it agree.
    """
    if isinstance(port, tuple):
        return ",".join(str(item) for item in port)
    return str(port)


def _addr_token(addr: str | None) -> str:
    """Render a demo address argument as ufw prints it back in a rule row.

    ``None`` and the any-address spellings normalize to ``Anywhere``, the
    column text ``UfwRules`` parses.
    """
    if addr in (None, "any", "Anywhere", "0.0.0.0/0", "::/0"):
        return "Anywhere"
    return addr


def rule_identity(
    action: str,
    direction: str,
    log: bool,
    to_addr: str,
    port: str,
    protocol: str,
    app: str,
    from_addr: str,
    from_port: str,
    interface: str,
    interface_out: str,
) -> frozenset:
    """The delete-matched identity of a rule, as a hashable frozenset.

    Only the fields ``ufw.rule``'s ``present=False`` matches on (the
    comment rides along with the rule but the delete grammar ignores it,
    and ``number``/``v6`` are position/family, not identity), so a
    captured row and the demo rule that would add it agree on the
    signature. The v6 twin ufw stores beside each rule shares the
    signature -- its ``from_addr`` normalizes back to the same value --
    so one key covers both families.
    """
    return frozenset(
        (
            ("action", action),
            ("direction", direction),
            ("log", log),
            ("to_addr", to_addr),
            ("port", port),
            ("protocol", protocol),
            ("app", app),
            ("from_addr", from_addr),
            ("from_port", from_port),
            ("interface", interface),
            ("interface_out", interface_out),
        )
    )


def demo_identity(rule: dict) -> frozenset:
    """The identity signature of one demo rule's ``ufw.rule`` kwargs."""
    return rule_identity(
        rule.get("action", "allow").upper(),
        "FWD" if rule.get("route") else rule.get("direction", "in").upper(),
        bool(rule.get("log", False)),
        _addr_token(rule.get("to_ip")),
        _port_token(rule["port"]) if rule.get("port") is not None else "",
        rule.get("protocol") or "",
        rule.get("app") or "",
        _addr_token(rule.get("from_ip")),
        _port_token(rule["from_port"]) if rule.get("from_port") is not None else "",
        rule.get("interface_in") or rule.get("interface") or "",
        rule.get("interface_out") or "",
    )


def captured_identity(rule: dict) -> frozenset:
    """The identity signature of one parsed ``UfwRules`` row."""
    return rule_identity(
        rule["action"],
        rule["direction"],
        bool(rule["log"]),
        rule["to_addr"],
        rule["port"],
        rule["protocol"],
        rule["app"],
        rule["from_addr"],
        rule["from_port"],
        rule["interface"],
        rule["interface_out"],
    )


def delete_kwargs(rule: dict) -> dict:
    """The ``ufw.rule`` kwargs that delete one demo rule by specification.

    Mirrors every identity field the operation matches on -- including
    ``action``/``direction``/``to_ip``/``app``/``log`` -- while leaving out
    the comment (ufw's comment-less delete ignores it) and ``insert``
    (which positions a new rule only). ``present=False`` renders the
    delete form.
    """
    return {
        "port": rule.get("port"),
        "from_port": rule.get("from_port"),
        "protocol": rule.get("protocol"),
        "action": rule.get("action", "allow"),
        "direction": rule.get("direction", "in"),
        "route": rule.get("route", False),
        "from_ip": rule.get("from_ip"),
        "to_ip": rule.get("to_ip"),
        "app": rule.get("app"),
        "interface": rule.get("interface"),
        "interface_in": rule.get("interface_in"),
        "interface_out": rule.get("interface_out"),
        "log": rule.get("log", False),
        "present": False,
    }


# Each host's stored ruleset signatures, read before the demo opened
# anything. Filled by ``main``; ``restore_deploy``
# reads only this static snapshot, so its two phases agree, and offline it
# is empty -- the restore builds nothing.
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Open the demo ruleset covering every ``ufw.rule`` option family.

    Allows SSH (twice), HTTP/HTTPS from a subnet, DNS replies from client
    ports and routed HTTP; then covers an application profile, a rate-limited
    and logged rule, an inserted port range, an outbound rule with an
    explicit destination, an IPv6-source rule, and deny/reject verdicts.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ufw rule changes need root, so every request elevates with the family's
    tool: ``sudo`` on Ubuntu, passwordless ``doas`` on Alpine.
    """
    rules = demo_rules(host.family)
    # The lockout guard: allow SSH before anything else.
    yield op(
        ufw.rule,
        name="Allow SSH inbound",
        when=is_supported,
        **rules[0],
        **privilege_kwargs(host.family),
    )
    # The same arguments again: a guaranteed no-op in the apply phase,
    # because the first add is already visible in the per-step cache.
    yield op(
        ufw.rule,
        name="Allow SSH inbound (again)",
        when=is_supported,
        **rules[0],
        **privilege_kwargs(host.family),
    )
    # A tuple multiport from one source network.
    yield op(
        ufw.rule,
        name="Allow HTTP/HTTPS from the internal subnet",
        when=is_supported,
        **rules[1],
        **privilege_kwargs(host.family),
    )
    # A source-port restriction: DNS replies from clients using high ports.
    yield op(
        ufw.rule,
        name="Allow DNS replies from client ports",
        when=is_supported,
        **rules[2],
        **privilege_kwargs(host.family),
    )
    # A routed rule with explicit input and output interfaces. Loopback keeps
    # the demo runnable on hosts without a second Ethernet interface.
    yield op(
        ufw.rule,
        name="Route HTTP through explicit interfaces",
        when=is_supported,
        **rules[3],
        **privilege_kwargs(host.family),
    )
    # An application-profile rule instead of raw ports -- the SSH profile
    # available on the host's family.
    yield op(
        ufw.rule,
        name="Allow the SSH application profile",
        when=is_supported,
        **rules[4],
        **privilege_kwargs(host.family),
    )
    # Rate limiting with packet logging: action="limit", log=True.
    yield op(
        ufw.rule,
        name="Rate-limit and log SSH on the alternate port",
        when=is_supported,
        **rules[5],
        **privilege_kwargs(host.family),
    )
    # A colon port range inserted at the head of the ruleset (insert=1).
    yield op(
        ufw.rule,
        name="Allow a metrics port range inserted at rule 1",
        when=is_supported,
        **rules[6],
        **privilege_kwargs(host.family),
    )
    # An outbound rule pinned to an explicit destination address (to_ip).
    yield op(
        ufw.rule,
        name="Allow outbound DNS to an explicit resolver",
        when=is_supported,
        **rules[7],
        **privilege_kwargs(host.family),
    )
    # An IPv6-only source prefix (a colon in from_ip selects the v6 family).
    yield op(
        ufw.rule,
        name="Allow HTTPS from the IPv6 documentation prefix",
        when=is_supported,
        **rules[8],
        **privilege_kwargs(host.family),
    )
    # Explicit deny and reject verdicts.
    yield op(
        ufw.rule,
        name="Deny inbound Telnet",
        when=is_supported,
        **rules[9],
        **privilege_kwargs(host.family),
    )
    yield op(
        ufw.rule,
        name="Reject inbound SMTP",
        when=is_supported,
        **rules[10],
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the ruleset the capture found.

    Branches only on ``ORIGINAL_RULES`` -- the pre-demo snapshot of
    ``UfwRules`` signatures -- so the restore pass stays deterministic
    across its phases. A demo rule the host did not already carry is
    deleted by its specification (``present=False``); the delete grammar
    matches on the rule's fields, so the comment (which the demo added but
    ufw's delete does not take) is left off. Snapshots are keyed without
    the comment, so a pre-existing rule that differs only in comment
    matches the snapshot: the demo's add (which matches on the comment)
    can create a duplicate the restore leaves in place rather than
    deleting the pre-existing rule. Restoring is itself
    fact-gated, so a delete for an already-absent rule plans a no-op
    rather than a failing ``ufw delete``. The supporting software is
    provisioned separately and neither started a daemon nor changed the
    active state, so there is no service undo here -- only the ruleset. A
    host never captured (or an unsupported host, via ``when``) builds
    nothing.
    """
    snapshot = ORIGINAL_RULES.get(host.name)
    if snapshot is None:
        return
    for rule in demo_rules(host.family):
        key = demo_identity(rule)
        if key not in snapshot:
            yield op(
                ufw.rule,
                name=f"Remove demo rule: {rule['comment']}",
                **delete_kwargs(rule),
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
        # their ruleset through the inventory's own connections (closed
        # below), before the demo mutates it.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")

        # Capture the stored ruleset now that ufw is provisioned -- before
        # the demo adds anything. The restore deletes exactly the demo
        # rules that are not already keyed here.
        rules_by_host = await gather_fact(hosts, UfwRules)
        for name, rules in rules_by_host.items():
            ORIGINAL_RULES[name] = frozenset(
                captured_identity(rule) for rule in rules
            )
        restore_needed = bool(ORIGINAL_RULES)
        print("\n== Original ruleset (captured for the restore pass) ==")
        print(
            json.dumps(
                {name: len(keys) for name, keys in ORIGINAL_RULES.items()},
            )
        )

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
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
        # The undo pass runs even when the demo failed midway -- partially
        # added rules are still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the ruleset altered, so it must
                # exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
