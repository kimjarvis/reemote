# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Generate unprotected GPG keys on the target host, idempotently, then remove them.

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
   (``--check`` stops after the plan), then remove the keys the run created in
   a ``cleanup`` deploy from a ``finally``.

``gpg.gen_key`` generates a key for ``"{real_name} <{email}>"`` in the
*executing user's* keychain from a gpg batch parameter block. One
``GpgGenKeyCommand`` renders a single ``sh -c`` that printf-pipes the
``Key-Type``/``Key-Length``/``Name-Real``/``Name-Email``/``Expire-Date``/
``%no-protection`` lines into ``gpg --batch --gen-key`` -- every field is
a hashable string, so no transfer is needed. The parameter is
``real_name``, not ``name``, because ``name`` is an ``op()``
meta-parameter (the request label). ``algo``, ``length`` and ``expire``
default to rsa/4096/never; passphrase-protected generation is
deliberately out of scope (``%no-protection`` is fixed -- secrets never
ride in plans or logs).

The operation is idempotent against the ``GpgKeys`` fact: when a key with
that exact uid already exists the generation is skipped and no command
is sent. Every request here stays unprivileged, so the keys are generated
in the *login user's* keychain -- the same keychain the ``GpgKeys`` fact
probe reads.

The deploy exercises both the defaults and the pinned options, each repeated
to show idempotence:

* The default rsa4096 / never-expiring key for ``Reemote Demo
  <demo@example.com>`` (generation is slow -- it needs entropy), then the same
  request again, a no-op in the apply phase through the fresh per-step
  ``GpgKeys`` read.
* A pinned ``algo="rsa"``, ``length=2048``, ``expire="2y"`` key for
  ``Reemote Short-Lived <shortlived@example.com>``, then its no-op repeat.

Unlike the other examples, the artifact identity is not known
controller-side before generation -- the fingerprint comes from the gpg
keychain -- so ``main`` snapshots the target-uid fingerprints in ``GpgKeys``
before applying, and in the ``finally`` reads ``GpgKeys`` again, records the
newly generated fingerprints, and drives the ``cleanup`` deploy to delete
each one with ``gpg.delete_key(secret=True)`` (which runs
``--delete-secret-and-public-keys``). Keys that already carried either uid
before the run are left untouched. The ``cleanup`` deploy yields nothing when
no new key was generated (for example when the apply failed early), so a
cleanup failure never masks the main failure and a cleanup failure after a
successful run exits non-zero.

No request carries a ``when`` guard: the deploy runs on every host the
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
so plan and log show a line per host instead of a
``[skipped: when guard ...]`` one.

This example assumes gpg is already provisioned on every host: run the
standalone ``provision_gpg.py --inventory inventory.json --present True``
first. It does not provision gpg itself -- it only imports the shared
``inventory_parser`` utility from the helper.

Run it with::

    uv run python examples/modules/gpg/gpg_gen_key.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    GpgKeys,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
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

# The default-option key identity: uid "Reemote Demo <demo@example.com>".
REAL_NAME = "Reemote Demo"
EMAIL = "demo@example.com"

# The pinned-option key identity: uid
# "Reemote Short-Lived <shortlived@example.com>".
SECOND_REAL_NAME = "Reemote Short-Lived"
SECOND_EMAIL = "shortlived@example.com"
SECOND_ALGO = "rsa"
SECOND_LENGTH = 2048
SECOND_EXPIRE = "2y"

# The exact uids the deploy manages; the before/after snapshots select keys by
# these uids.
TARGET_UIDS = (
    f"{REAL_NAME} <{EMAIL}>",
    f"{SECOND_REAL_NAME} <{SECOND_EMAIL}>",
)

# Per-host fingerprints observed before the apply, so cleanup preserves any
# key that already carried a target uid.
PREEXISTING_KEYS: dict[str, tuple[str, ...]] = {}

# Per-host fingerprints the apply generated -- the cleanup deploy's input.
GENERATED_KEYS: dict[str, tuple[str, ...]] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Generate the two demo keys in the login keychain, each with a repeat.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The repeats demonstrate idempotence: each apply-phase fact read sees the
    uid the first generation created and reports no change. Every request is
    unprivileged, targeting the login user's keychain.
    """
    yield op(
        gpg.gen_key,
        name="Generate demo GPG key (defaults: rsa4096, never expires)",
        real_name=REAL_NAME,
        email=EMAIL,
    )
    yield op(
        gpg.gen_key,
        name="Generate demo GPG key (defaults, again)",
        real_name=REAL_NAME,
        email=EMAIL,
    )
    yield op(
        gpg.gen_key,
        name="Generate short-lived GPG key (pinned algo/length/expire)",
        real_name=SECOND_REAL_NAME,
        email=SECOND_EMAIL,
        algo=SECOND_ALGO,
        length=SECOND_LENGTH,
        expire=SECOND_EXPIRE,
    )
    yield op(
        gpg.gen_key,
        name="Generate short-lived GPG key (pinned options, again)",
        real_name=SECOND_REAL_NAME,
        email=SECOND_EMAIL,
        algo=SECOND_ALGO,
        length=SECOND_LENGTH,
        expire=SECOND_EXPIRE,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Delete the keys the apply generated for this host.

    The fingerprint list is populated by ``main`` from the post-apply
    ``GpgKeys`` read. With nothing generated (the offline harness, or a run
    that failed before generation) the deploy yields no request.
    """
    for fingerprint in GENERATED_KEYS.get(host.name, ()):
        yield op(
            gpg.delete_key,
            name="Delete a generated demo GPG key",
            keyid=fingerprint,
            secret=True,
        )


async def _target_key_fingerprints(
    inventory: list[dict],
) -> dict[str, tuple[str, ...]]:
    """Read ``GpgKeys`` on every host and return target-uid fingerprints.

    Opens its own short-lived hosts (closed in ``finally``) so it never
    shares connections with ``run``'s materialized hosts. Every host is read
    with the login user's gpg keychain, matching the unprivileged operation.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        keys = await gather_fact(hosts, GpgKeys)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        host.name: tuple(
            key["fingerprint"]
            for key in keys[host.name]
            if key.get("uid") in TARGET_UIDS and key.get("fingerprint")
        )
        for host in hosts
    }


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

        PREEXISTING_KEYS.clear()
        GENERATED_KEYS.clear()
        ok = False
        try:
            # Record target-uid keys that predate the run so cleanup leaves
            # them alone.
            PREEXISTING_KEYS.update(await _target_key_fingerprints(inventory))

            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up generated demo keys ==")
            try:
                current = await _target_key_fingerprints(inventory)
                for host_name, fingerprints in current.items():
                    preexisting = set(PREEXISTING_KEYS.get(host_name, ()))
                    GENERATED_KEYS[host_name] = tuple(
                        fpr for fpr in fingerprints if fpr not in preexisting
                    )
                if any(GENERATED_KEYS.values()):
                    await run(inventory, cleanup)
                else:
                    print("== No generated demo keys to remove ==")
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
