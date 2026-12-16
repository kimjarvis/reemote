# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: preserve or create a keypair with ``wireguard.ensure_keypair``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Snapshot whether ``/etc/wireguard/wg0.key`` and ``/etc/wireguard`` already
   exist, using an elevated probe because the directory is root-owned.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

All three reemote families are covered: Ubuntu, RedHat and Alpine. Every
request elevates with the family's tool -- ``sudo`` on Ubuntu and RedHat and
passwordless ``doas`` on Alpine. The operation validates the private-key file
and reconciles its ``root:root`` ownership and mode ``0600``; only an absent
file is generated under ``umask 077`` and published with an atomic no-replace
link. A live public key without its private file is an error, not a reason to
rotate the key. A second apply therefore reports no change instead of locking
out peers.

The script is self-restoring. Its ``finally`` pass removes the key and then the
directory only on hosts where they were originally absent -- the artifacts this
example created. It never removes a pre-existing key, and metadata repaired on
an existing key is security convergence that is deliberately not reverted. The
restore pass runs only after a real apply, never under ``--check``.

This example assumes WireGuard is already provisioned on the hosts: run the
standalone ``provision_wireguard.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
such as ``inventory_parser`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/wireguard/wireguard_keypair.py --inventory inventory.json
"""

import asyncio
import json
import shlex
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
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    validate_inventory,
    wireguard,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_wireguard`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_wireguard import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs

# The paths ``ensure_keypair`` manages for the default interface.
KEY_DIR = "/etc/wireguard"
KEY_PATH = "/etc/wireguard/wg0.key"

# Elevated probes and removals, each wrapped in an explicit ``sh -c`` because
# elevated sudo/doas execute their command directly rather than via a shell.
_PROBE_SCRIPT = (
    f"if [ -e {KEY_PATH} ]; then printf 'key\\n'; fi; "
    f"if [ -d {KEY_DIR} ]; then printf 'dir\\n'; fi; true"
)
_PROBE_COMMAND = f"sh -c {shlex.quote(_PROBE_SCRIPT)}"
_REMOVE_KEY_COMMAND = f"sh -c {shlex.quote(f'rm -f -- {KEY_PATH}')}"
_REMOVE_DIR_COMMAND = f"sh -c {shlex.quote(f'rmdir -- {KEY_DIR} 2>/dev/null || true')}"

# Each host's pre-demo artifact state, captured before the dry plan. The
# restore pass removes only artifacts this example created; offline the
# snapshots are empty and nothing is built.
ORIGINAL_KEY: dict[str, bool] = {}
ORIGINAL_DIR: dict[str, bool] = {}


async def _elevated_shell(
    entries: list[dict[str, Any]], command: str
) -> dict[str, Any]:
    """Fan one ``Shell`` command out over entries, elevating per family."""
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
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


def _raise_on_failure(results: dict[str, Any], command: str) -> None:
    """Raise ``CommandError`` naming the first host whose command failed."""
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


def _parse_probe(output: str) -> tuple[bool, bool]:
    """Parse the probe's ``key`` and ``dir`` marker lines."""
    key = False
    directory = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped == "key":
            key = True
        elif stripped == "dir":
            directory = True
    return key, directory


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the wg0 key exists without ever rotating an existing key.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The operation itself validates the key and reconciles its metadata,
    generating one only when the file is absent.
    """
    yield op(
        wireguard.ensure_keypair,
        name="Ensure wg0 keypair",
        interface="wg0",
        **privilege_kwargs(host.family),
    )


async def restore(entries: list[dict[str, Any]]) -> None:
    """Remove the key and directory this example created.

    Two ordered passes: hosts whose key was absent beforehand get ``rm -f``,
    then hosts whose directory was absent get a tolerant ``rmdir`` so a
    non-empty pre-existing directory is never touched. Both commands are
    idempotent, so a run that failed before creating anything is harmless.
    """
    key_entries = [entry for entry in entries if ORIGINAL_KEY.get(entry["host"]) is False]
    if key_entries:
        results = await _elevated_shell(key_entries, _REMOVE_KEY_COMMAND)
        _raise_on_failure(results, _REMOVE_KEY_COMMAND)
    dir_entries = [entry for entry in entries if ORIGINAL_DIR.get(entry["host"]) is False]
    if dir_entries:
        results = await _elevated_shell(dir_entries, _REMOVE_DIR_COMMAND)
        _raise_on_failure(results, _REMOVE_DIR_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    supported: list[dict[str, Any]] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to ensure =="
            )
            return

        # Snapshot the key and directory state before anything changes. The
        # probe is elevated because /etc/wireguard is root-owned.
        probe = await _elevated_shell(supported, _PROBE_COMMAND)
        _raise_on_failure(probe, _PROBE_COMMAND)
        for entry in supported:
            name = entry["host"]
            key, directory = _parse_probe(probe[name]["stdout"] or "")
            ORIGINAL_KEY[name] = key
            ORIGINAL_DIR[name] = directory
        print(
            "\n== Original key/directory state "
            "(captured for the restore pass) =="
        )
        print(
            json.dumps(
                {
                    name: {"key": ORIGINAL_KEY[name], "dir": ORIGINAL_DIR[name]}
                    for name in ORIGINAL_KEY
                },
                indent=2,
            )
        )

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(supported, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(supported, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove artifacts this example created, whatever happened above.
            # A restore failure must not replace the deploy's own error: print
            # it and exit non-zero only when the deploy itself succeeded.
            print("\n== Restore pass (undo the example) ==")
            try:
                await restore(supported)
            except Exception as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
