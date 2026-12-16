# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: add and remove CrowdSec decisions across every target kind.

The deploy is branch-free: ``decision`` reads ``CrowdSecDecisions`` in both
phases and yields a command only when the requested presence differs. It
exercises the operation's three shapes in one run -- an ``ip`` ban, a CIDR
``range`` ban, and a non-default ``captcha`` decision type for another address
-- each with its own ``duration`` and ``reason``. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots ``CrowdSecDecisions`` before planning so it can undo its own change.
The restore pass runs from a ``finally`` after the apply attempt and deletes
only the decisions the demo added -- a target that already carried its
decision keeps it. Because the module matches a decision on value, scope and
type, each of the three targets is checked independently.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/crowdsec/crowdsec_decisions.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CrowdSecDecisions,
    Host,
    InventoryError,
    OperationRequest,
    crowdsec,
    op,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crowdsec_example_common import gather_values, is_supported, run_example
from provision_crowdsec import inventory_parser, privilege_kwargs

# One target per decision shape: an IP ban, a CIDR range ban and an IP with a
# non-default decision type and its own duration and reason. Constants so the
# deploy and the restore pass name the same identities.
DEMO_IP = "192.0.2.10"
DEMO_RANGE = "198.51.100.0/24"
CAPTCHA_IP = "192.0.2.11"

# Hosts where each target was already decided before the demo; filled by
# ``main``. ``restore_deploy`` reads only these static snapshots, so its two
# phases agree, and offline they are empty -- the restore deletes all three.
ORIGINALLY_BANNED_IP: frozenset[str] = frozenset()
ORIGINALLY_BANNED_RANGE: frozenset[str] = frozenset()
ORIGINALLY_CAPTCHA_IP: frozenset[str] = frozenset()


def _has_decision(
    rows: list[dict[str, object]],
    *,
    scope: str,
    value: str,
    decision_type: str,
) -> bool:
    """Whether *rows* already holds a decision for this scope, value and type."""
    return any(
        row.get("value") == value
        and str(row.get("scope", "")).lower() == scope
        and str(row.get("type", "ban")).lower() == decision_type.lower()
        for row in rows
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request the three demo decisions, independent of pre-existing state."""
    yield op(
        crowdsec.decision,
        name="Ban 192.0.2.10",
        ip=DEMO_IP,
        duration="4h",
        reason="reemote demonstration",
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        crowdsec.decision,
        name="Ban the 198.51.100.0/24 range",
        range=DEMO_RANGE,
        duration="2h",
        reason="reemote range demonstration",
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        crowdsec.decision,
        name="Captcha 192.0.2.11",
        ip=CAPTCHA_IP,
        duration="1h",
        reason="reemote captcha demonstration",
        decision_type="captcha",
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Delete the three demo decisions on hosts where the demo added them.

    Branches only on the three pre-demo snapshots of ``CrowdSecDecisions`` --
    so the restore pass stays deterministic across its phases. A target that
    already carried its decision keeps it; a target the demo added is deleted
    again, and the delete is fact-gated, so a decision that never landed plans
    no change.
    """
    if host.name not in ORIGINALLY_BANNED_IP:
        yield op(
            crowdsec.decision,
            name="Remove the demo ban",
            ip=DEMO_IP,
            decision_type="ban",
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    if host.name not in ORIGINALLY_BANNED_RANGE:
        yield op(
            crowdsec.decision,
            name="Remove the demo range ban",
            range=DEMO_RANGE,
            decision_type="ban",
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    if host.name not in ORIGINALLY_CAPTCHA_IP:
        yield op(
            crowdsec.decision,
            name="Remove the demo captcha decision",
            ip=CAPTCHA_IP,
            decision_type="captcha",
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    global ORIGINALLY_BANNED_IP, ORIGINALLY_BANNED_RANGE, ORIGINALLY_CAPTCHA_IP
    decisions = await gather_values(inventory, CrowdSecDecisions)
    ORIGINALLY_BANNED_IP = frozenset(
        host
        for host, rows in decisions.items()
        if _has_decision(rows, scope="ip", value=DEMO_IP, decision_type="ban")
    )
    ORIGINALLY_BANNED_RANGE = frozenset(
        host
        for host, rows in decisions.items()
        if _has_decision(
            rows, scope="range", value=DEMO_RANGE, decision_type="ban"
        )
    )
    ORIGINALLY_CAPTCHA_IP = frozenset(
        host
        for host, rows in decisions.items()
        if _has_decision(
            rows, scope="ip", value=CAPTCHA_IP, decision_type="captcha"
        )
    )
    print("\n== Original decisions (captured for the restore pass) ==")
    print(
        json.dumps(
            {
                f"ip:{DEMO_IP}:ban": sorted(ORIGINALLY_BANNED_IP),
                f"range:{DEMO_RANGE}:ban": sorted(ORIGINALLY_BANNED_RANGE),
                f"ip:{CAPTCHA_IP}:captcha": sorted(ORIGINALLY_CAPTCHA_IP),
            },
            indent=2,
            sort_keys=True,
        )
    )

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
