# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Refresh GPG keys on the target hosts from the keyservers.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate, so every host in
   the inventory runs the same requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

``gpg.refresh_keys`` is the gpg namespace's only keyserver touchpoint
(``gpg.key`` deliberately dropped its ``keyserver`` install). One
``GpgRefreshKeysCommand`` renders ``gpg --batch --refresh-keys`` with the
requested key ids appended (``0x`` prefixes accepted), or no ids to
refresh every key in the *executing user's* keychain. The ids ride as a
module-level *tuple* -- ``OperationRequest`` kwargs must stay hashable,
so a list would be rejected by ``op()``.

The operation is stateless/non-idempotent: whether a keyserver holds an
update is unknowable without contacting it, so the refresh always runs
and always reports a change -- every request below stays changed even in
the apply log. Every request is unprivileged and acts on the *login user's*
keychain, the same keychain the ``GpgKeys`` fact probe reads.

The deploy covers both forms: the same key id refreshed twice (keyids
supplied, ``0x`` prefix accepted), then a refresh with no keyids at all,
which asks gpg to refresh every key in the keychain.

**This example is harmless on the shared demo hosts**: the key id below is
absent from every demo host's login keychain, so gpg refreshes nothing and
exits 0 without waiting on a keyserver; an empty keychain likewise makes
the no-keyid refresh a no-op. Point the id (or the empty request) at real
keys and run it when you actually want the refresh -- unreachable
keyservers surface as ``CommandError``.

No request carries a ``when`` guard: the deploy runs on every host the
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
so plan and log show a line per host instead of a
``[skipped: when guard ...]`` one.

This example assumes gpg is already provisioned on every host: run the
standalone ``provision_gpg.py --inventory inventory.json --present True``
first. It does not provision gpg itself -- it only imports the shared
``inventory_parser`` utility from the helper. The operation creates no
example artifacts of its own (it only refreshes gpg's keyserver metadata),
so there is no cleanup deploy.

Run it with::

    uv run python examples/modules/gpg/gpg_refresh_keys.py --inventory inventory.json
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
    format_log,
    format_plan,
    gpg,
    op,
    run,
    validate_inventory,
)

# The gpg provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_gpg`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_gpg import inventory_parser

# The keys to refresh, as a tuple: OperationRequest kwargs must stay
# hashable (a list would raise UnhashableArgumentError). The id is absent
# from the demo keychains, so gpg exits 0 without contacting a keyserver.
KEYIDS = ("0x0EBFCD88",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Refresh one named key twice, then refresh every key in the keychain.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The refresh is stateless, so every request reports a change -- the
    repeat is not a no-op even though the first just refreshed. All requests
    are unprivileged: they act on the login user's keychain.
    """
    yield op(
        gpg.refresh_keys,
        name="Refresh named demo GPG key",
        keyids=KEYIDS,
    )
    yield op(
        gpg.refresh_keys,
        name="Refresh named demo GPG key (again, stateless)",
        keyids=KEYIDS,
    )
    yield op(
        gpg.refresh_keys,
        name="Refresh every key in the login keychain",
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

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


if __name__ == "__main__":
    asyncio.run(main())
