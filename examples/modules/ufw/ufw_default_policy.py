# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set ufw's default routed policy on real Ubuntu and Alpine hosts, then undo it.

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

``ufw.default_policy`` validates the direction (``incoming``/``outgoing``/
``routed``) and the policy word (``allow``/``deny``/``reject``), reads the
``UfwStatus`` fact and yields ``ufw default <policy> <direction>`` only
when that direction's current default differs. The target here is
``routed`` -- the forwarded-traffic default a non-router host can safely
deny. ``incoming`` is deliberately left alone: denying incoming without
first allowing SSH would lock the deploy out of its own hosts.

The deploy yields the same policy request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first ``ufw default``
and reports the routed policy is already deny.

ufw is packaged in the Ubuntu and Alpine archives, which is why this deploy
targets those two families; RedHat is unsupported and not recommended, and on
any other family every request would fail on ``command not found``.
The other scripts in this directory assume ufw is already present on their
hosts; they do not provision it. Run ``provision_ufw.py --inventory
inventory.json --present True`` first to install ufw, then run this example.

The script does not leave the routed default changed: ``main`` reads the
``DEFAULT_FORWARD_POLICY`` line of ``/etc/default/ufw`` *before* the demo
(the ``UfwStatus`` routed word is empty while the
firewall is down, so the file is the authoritative source), and a restore
pass driven from a ``finally`` sets the policy back to that captured word
whenever it differs from the demo's ``deny``. A host already defaulting to
``deny`` planned no meaningful change and needs no undo; an unroutable
capture (no ``/etc/default/ufw`` to read) builds nothing rather than
guessing. Even an interrupted demo therefore hands the host back its
original default policy.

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

    uv run python examples/modules/ufw/ufw_default_policy.py --inventory inventory.json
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
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    ufw,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ufw import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs

# The routed default the demo sets, and the file that stores it. The
# ``ufw default ... routed`` command writes ``DEFAULT_FORWARD_POLICY``,
# whose ``DROP``/``ACCEPT``/``REJECT`` token maps onto the operation's
# ``deny``/``allow``/``reject`` vocabulary.
POLICY = "deny"
POLICY_FILE = "/etc/default/ufw"
_POLICY_WORDS = {"ACCEPT": "allow", "DROP": "deny", "REJECT": "reject"}

# Each host's original routed policy word (``allow``/``deny``/``reject``)
# read from ``/etc/default/ufw`` before the demo.
# Filled by ``main``; ``restore_deploy`` reads only this static snapshot,
# so its two phases agree, and offline it is empty -- the restore builds
# nothing.
ORIGINAL_ROUTED: dict[str, str] = {}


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


def _parse_forward_policy(stdout: str) -> str | None:
    """Reduce a ``DEFAULT_FORWARD_POLICY="TOKEN"`` line to a policy word.

    Returns the mapped ``allow``/``deny``/``reject`` word, or ``None`` when
    no parsable line is present (no file, or an unreadable one) so the
    restore leaves the policy alone rather than guessing a baseline.
    """
    for line in stdout.splitlines():
        head, _, value = line.partition("=")
        if head.strip() != "DEFAULT_FORWARD_POLICY":
            continue
        token = value.strip().strip("'\"").upper()
        return _POLICY_WORDS.get(token)
    return None


async def probe_routed(hosts: list[Host]) -> None:
    """Read the original routed default before the demo changes it.

    One ``grep`` of ``/etc/default/ufw``; the trailing ``true`` keeps the
    shell green on a host with no such file, and ``Shell`` reports the exit
    status as data. The file is normally world-readable; the ``sudo -n`` retry
    covers the tightened 0640 installs on Ubuntu and the ``doas -n`` retry
    covers them on Alpine, which ships no sudo.
    """
    results = await gather_action(
        hosts,
        Shell,
        command=(
            f"grep -E '^DEFAULT_FORWARD_POLICY' {POLICY_FILE} 2>/dev/null "
            f"|| sudo -n grep -E '^DEFAULT_FORWARD_POLICY' {POLICY_FILE} 2>/dev/null "
            f"|| doas -n grep -E '^DEFAULT_FORWARD_POLICY' {POLICY_FILE} "
            "2>/dev/null; true"
        ),
    )
    for name, result in results.items():
        word = _parse_forward_policy(result["stdout"])
        if word is not None:
            ORIGINAL_ROUTED[name] = word


def deploy(host: Host) -> Generator[OperationRequest]:
    """Deny routed traffic by default, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ufw default needs root, so every request elevates with the family's tool:
    ``sudo`` on Ubuntu, passwordless ``doas`` on Alpine.
    """
    yield op(
        ufw.default_policy,
        name="Deny routed traffic by default",
        direction="routed",
        policy=POLICY,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        ufw.default_policy,
        name="Deny routed traffic by default (again)",
        direction="routed",
        policy=POLICY,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the routed default the capture found.

    Branches only on ``ORIGINAL_ROUTED`` -- the pre-demo file snapshot --
    so the restore pass stays deterministic across its phases. A routed
    default the demo moved (captured ``!= deny``) is set back to the
    captured word; a host already denying routed traffic, and a host whose
    file could not be read, build nothing. The operation is fact-gated, so
    an already-correct policy plans a no-op rather than a failing command.
    """
    original = ORIGINAL_ROUTED.get(host.name)
    if original is not None and original != POLICY:
        yield op(
            ufw.default_policy,
            name=f"Restore routed default to {original}",
            direction="routed",
            policy=original,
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
        # their file through the inventory's own connections (closed
        # below), before the demo mutates it.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")

        # Capture the original routed default now that ufw is provisioned
        # (and so its config file is present) -- before the demo rewrites
        # it. The restore sets the policy back exactly when it differs from
        # deny.
        await probe_routed(hosts)
        restore_needed = bool(ORIGINAL_ROUTED)
        print("\n== Original routed default (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_ROUTED))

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
        # The undo pass runs even when the demo failed midway -- a routed
        # default the demo already moved is still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the default policy altered, so it
                # must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
