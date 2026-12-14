# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set ufw's logging level on real Ubuntu and Alpine hosts, then undo it.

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

``ufw.logging`` validates the level (``off``/``on``/``low``/``medium``/
``high``/``full``), reads the ``logging`` word of the ``UfwStatus`` fact
and yields ``ufw logging <level>`` only when it differs. ``on`` mirrors
ufw's own semantics: it keeps the current level when already logging and
only turns logging on (at ``low``) when it is off. The target here is
``low`` -- ufw's installation default, enough to audit blocked packets
without flooding the kernel log.

The deploy yields the same logging request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first ``ufw logging``
and reports logging is already low.

ufw is packaged in the Ubuntu and Alpine archives, which is why this deploy
targets those two families; RedHat is unsupported and not recommended, and on
any other family every request would fail on ``command not found``.
The other scripts in this directory assume ufw is already present on their
hosts; they do not provision it. Run ``provision_ufw.py --inventory
inventory.json --present True`` first to install ufw, then run this example.

The script does not leave the logging level changed: ``main`` reads the
``LOGLEVEL`` line of ``/etc/ufw/ufw.conf`` *before*
the demo (the ``UfwStatus`` logging word is empty while the firewall is
down, so the file is the authoritative source), and a restore pass driven
from a ``finally`` sets the level back to that captured word whenever it
differs from the demo's ``low``. A host already logging at ``low`` needs no
undo; an unreadable capture builds nothing rather than guessing a baseline.
Even an interrupted demo therefore hands the host back its original logging
level.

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

    uv run python examples/modules/ufw/ufw_logging.py --inventory inventory.json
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

# The logging level the demo sets, and the file that stores it. The
# ``ufw logging <level>`` command writes ``LOGLEVEL`` with the level word
# verbatim (never ``on`` -- ufw resolves that to a concrete level first),
# so the captured token is directly restorable.
LEVEL = "low"
LEVEL_FILE = "/etc/ufw/ufw.conf"
_LEVEL_WORDS = {"off", "low", "medium", "high", "full"}

# Each host's original logging level word read from ``/etc/ufw/ufw.conf``
# before the demo. Filled by ``main``;
# ``restore_deploy`` reads only this static snapshot, so its two phases
# agree, and offline it is empty -- the restore builds nothing.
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


def _parse_loglevel(stdout: str) -> str | None:
    """Reduce a ``LOGLEVEL=word`` line to a level word.

    Returns one of ``off``/``low``/``medium``/``high``/``full``, or ``None``
    when no recognized line is present (no file, or an unreadable one) so
    the restore leaves the level alone rather than guessing a baseline.
    """
    for line in stdout.splitlines():
        head, _, value = line.partition("=")
        if head.strip() != "LOGLEVEL":
            continue
        word = value.strip().strip("'\"").lower()
        return word if word in _LEVEL_WORDS else None
    return None


async def probe_logging(hosts: list[Host]) -> None:
    """Read the original logging level before the demo changes it.

    One ``grep`` of ``/etc/ufw/ufw.conf``; the trailing ``true`` keeps the
    shell green on a host with no such file, and ``Shell`` reports the exit
    status as data. The ``sudo -n`` retry covers the root-only 0640 file on
    Ubuntu and the ``doas -n`` retry covers it on Alpine, which ships no sudo.
    """
    results = await gather_action(
        hosts,
        Shell,
        command=(
            f"grep -E '^LOGLEVEL' {LEVEL_FILE} 2>/dev/null "
            f"|| sudo -n grep -E '^LOGLEVEL' {LEVEL_FILE} 2>/dev/null "
            f"|| doas -n grep -E '^LOGLEVEL' {LEVEL_FILE} 2>/dev/null; true"
        ),
    )
    for name, result in results.items():
        word = _parse_loglevel(result["stdout"])
        if word is not None:
            ORIGINAL_LOGLEVEL[name] = word


def deploy(host: Host) -> Generator[OperationRequest]:
    """Set the logging level to low, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ufw logging needs root, so every request elevates with the family's tool:
    ``sudo`` on Ubuntu, passwordless ``doas`` on Alpine.
    """
    yield op(
        ufw.logging,
        name="Log blocked packets at the low level",
        level=LEVEL,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        ufw.logging,
        name="Log blocked packets at the low level (again)",
        level=LEVEL,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the logging level the capture found.

    Branches only on ``ORIGINAL_LOGLEVEL`` -- the pre-demo file snapshot --
    so the restore pass stays deterministic across its phases. A level the
    demo moved (captured ``!= low``) is set back to the captured word; a
    host already logging at ``low``, and a host whose file could not be
    read, build nothing. The operation is fact-gated, so an already-correct
    level plans a no-op rather than a failing command.
    """
    original = ORIGINAL_LOGLEVEL.get(host.name)
    if original is not None and original != LEVEL:
        yield op(
            ufw.logging,
            name=f"Restore logging level to {original}",
            level=original,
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

        # Capture the original logging level now that ufw is provisioned
        # (and so its config file is present) -- before the demo rewrites
        # it. The restore sets the level back exactly when it differs from
        # low.
        await probe_logging(hosts)
        restore_needed = bool(ORIGINAL_LOGLEVEL)
        print("\n== Original logging level (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_LOGLEVEL))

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
        # The undo pass runs even when the demo failed midway -- a logging
        # level the demo already moved is still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the logging level altered, so it
                # must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
