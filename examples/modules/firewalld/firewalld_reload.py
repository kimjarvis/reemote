# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload the firewall with ``firewalld.reload``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes. ``run`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``.

``firewalld.reload`` is a reemote original (the baseline ships no firewalld
module): it is the bridge between firewalld's two configurations, with
three modes -- ``reload`` (the default: apply permanent to runtime,
keeping connection state; this is what makes permanent-only creations
like new zones, service definitions and ipsets appear at runtime),
``complete_reload`` (the same but dropping all connection state -- use
only when conntrack entries must be flushed) and
``runtime_to_permanent`` (the reverse: persist the runtime configuration
to disk). An unknown mode raises ``ValueError``. Unlike every other
firewalld operation this one is **stateless**: a reload is an event, not
a state, so it always yields and always reports changed -- which is why
the script yields it *once* rather than the twice-for-idempotence
pattern the membership examples use. In a larger deploy it belongs
*after* the permanent-only changes (see
``examples/modules/firewalld/firewalld_zone.py`` for the
zone-then-reload composition); the dual-apply membership operations do
not need it.

``firewall-cmd`` writes daemon state, so the request is flagged
``sudo=True`` and the driver elevates its command over SSH.

The example assumes firewalld is already installed and running on the
supported hosts: run ``provision_firewalld.py --inventory inventory.json
--present True`` first if it is not. The example does not provision the
daemon itself -- it only imports the shared inventory parser from that
script. firewalld's daemon performs the privileged kernel work, so
``firewall-cmd`` mutations succeed even when sudo lands in a confined
SELinux domain.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to
target your machines.

The script leaves nothing behind: the demo's ``reload`` mode is an event,
not a state -- it applies the permanent configuration to the runtime and
keeps connection state, so re-applying it restores nothing. (The other
modes are not neutral like this: ``complete_reload`` drops connection
tracking, and ``runtime_to_permanent`` writes the runtime out to disk --
neither can be undone here, which is why the demo keeps to ``reload``.)
``--check`` stops after the plan and makes no host changes, and the
firewalld package installed by the provisioner stays installed. Even an
interrupted demo therefore leaves the firewall configuration converged.

Run it with::

    uv run python examples/modules/firewalld/firewalld_reload.py --inventory inventory.json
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
    firewalld,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_firewalld import SUPPORTED_FAMILIES, inventory_parser

# The reload mode: apply permanent to runtime, keeping connection state.
MODE = "reload"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Reload the firewall -- once, because the operation is stateless.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    A reload always runs and always reports changed, in both phases --
    there is no fact to compare an event against, so no second request
    is yielded here.

    ``firewall-cmd`` writes daemon state, so the request is flagged
    ``sudo=True`` and the driver elevates its command over SSH.
    """
    yield op(
        firewalld.reload,
        name="Reload firewalld",
        mode=MODE,
        sudo=True,
        when=is_redhat,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. (The stateless reload plans as changed
        # even in the dry run -- nothing is sent.)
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
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())