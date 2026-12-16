# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Assign ownertrust to a GPG key on the target host, idempotently.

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
   (``--check`` stops after the plan), then remove the example's own artifacts
   in a ``cleanup`` deploy from a ``finally``.

``gpg.trust`` assigns ownertrust to a full fingerprint in the *executing
user's* trust database. One ``GpgTrustCommand`` renders a single
``sh -c`` that printf-pipes one ``<fpr>:<n>:`` line into
``gpg --batch --import-ownertrust``. ``level`` is one of ``unknown``,
``never``, ``marginal``, ``full`` or ``ultimate`` (anything else raises
``ValueError`` before a command is sent) and maps to gpg's numeric
values (unknown=1, never=2, marginal=3, full=4, ultimate=6).

The operation is idempotent against the ``GpgTrust`` fact, compared by
level *name*: a trustdb entry of 5 or 6 both satisfy ``ultimate`` (gpg
itself exports a freshly generated own key as 6). A fingerprint already
at the requested level reports no change and sends nothing.

To exercise ownertrust on a real key without touching shared pre-existing
state, the deploy first imports the embedded Docker CE release signing key
(a public key) into the *login user's* keychain with ``gpg.import_key``.
Every request stays unprivileged, so the keychain and trust database are
the ones the ``GpgKeys`` and ``GpgTrust`` fact probes read. The deploy then
walks every trust level in sequence -- ``unknown``, ``never``, ``marginal``,
``full`` and ``ultimate`` -- each changing the assignment in the apply
phase, followed by a repeat of ``ultimate`` that reports no change through
the fresh per-step ``GpgTrust`` read.

No request carries a ``when`` guard: the deploy runs on every host the
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
so plan and log show a line per host instead of a
``[skipped: when guard ...]`` one. All requests are unprivileged: they act
on the login user's keychain and trust database.

This example assumes gpg is already provisioned on every host: run the
standalone ``provision_gpg.py --inventory inventory.json --present True``
first. It does not provision gpg itself -- it only imports the shared
``inventory_parser`` utility from the helper.

The ``cleanup`` deploy deletes the staged demo key with ``gpg.delete_key``;
gpg removes the key's ownertrust assignment along with it, so the login
user's keychain and trust database are left as found. The embedded stream
is defined once at module level because ``OperationRequest`` compares it by
identity across phases.

Run it with::

    uv run python examples/modules/gpg/gpg_trust.py --inventory inventory.json
"""

import asyncio
import io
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

# The disposable public key the example stages before assigning ownertrust.
# ONE module-level stream: OperationRequest compares the IO object by identity
# across the prepare and apply phases.
GPG_KEY = io.BytesIO(
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    b"\n"
    b"mQINBFit5IEBEADDt86QpYKz5flnCsOyZ/fk3WwBKxfDjwHf/GIflo+4GWAXS7wJ\n"
    b"1PSzPsvSDATV10J44i5WQzh99q+lZvFCVRFiNhRmlmcXG+rk1QmDh3fsCCj9Q/yP\n"
    b"w8jn3Hx0zDtz8PIB/18ReftYJzUo34COLiHn8WiY20uGCF2pjdPgfxE+K454c4G7\n"
    b"gKFqVUFYgPug2CS0quaBB5b0rpFUdzTeI5RCStd27nHCpuSDCvRYAfdv+4Y1yiVh\n"
    b"KKdoe3Smj+RnXeVMgDxtH9FJibZ3DK7WnMN2yeob6VqXox+FvKYJCCLkbQgQmE50\n"
    b"uVK0uN71A1mQDcTRKQ2q3fFGlMTqJbbzr3LwnCBE6hV0a36t+DABtZTmz5O69xdJ\n"
    b"WGdBeePCnWVqtDb/BdEYz7hPKskcZBarygCCe2Xi7sZieoFZuq6ltPoCsdfEdfbO\n"
    b"+VBVKJnExqNZCcFUTEnbH4CldWROOzMS8BGUlkGpa59Sl1t0QcmWlw1EbkeMQNrN\n"
    b"spdR8lobcdNS9bpAJQqSHRZh3cAM9mA3Yq/bssUS/P2quRXLjJ9mIv3dky9C3udM\n"
    b"+q2unvnbNpPtIUly76FJ3s8g8sHeOnmYcKqNGqHq2Q3kMdA2eIbI0MqfOIo2+Xk0\n"
    b"rNt3ctq3g+cQiorcN3rdHPsTRSAcp+NCz1QF9TwXYtH1XV24A6QMO0+CZwARAQAB\n"
    b"tCtEb2NrZXIgUmVsZWFzZSAoQ0UgcnBtKSA8ZG9ja2VyQGRvY2tlci5jb20+iQI3\n"
    b"BBMBCgAhBQJYrep4AhsvBQsJCAcDBRUKCQgLBRYCAwEAAh4BAheAAAoJEMUv62ti\n"
    b"Hp816C0P/iP+1uhSa6Qq3TIc5sIFE5JHxOO6y0R97cUdAmCbEqBiJHUPNQDQaaRG\n"
    b"VYBm0K013Q1gcJeUJvS32gthmIvhkstw7KTodwOM8Kl11CCqZ07NPFef1b2SaJ7l\n"
    b"TYpyUsT9+e343ph+O4C1oUQw6flaAJe+8ATCmI/4KxfhIjD2a/Q1voR5tUIxfexC\n"
    b"/LZTx05gyf2mAgEWlRm/cGTStNfqDN1uoKMlV+WFuB1j2oTUuO1/dr8mL+FgZAM3\n"
    b"ntWFo9gQCllNV9ahYOON2gkoZoNuPUnHsf4Bj6BQJnIXbAhMk9H2sZzwUi9bgObZ\n"
    b"XO8+OrP4D4B9kCAKqqaQqA+O46LzO2vhN74lm/Fy6PumHuviqDBdN+HgtRPMUuao\n"
    b"xnuVJSvBu9sPdgT/pR1N9u/KnfAnnLtR6g+fx4mWz+ts/riB/KRHzXd+44jGKZra\n"
    b"IhTMfniguMJNsyEOO0AN8Tqcl0eRBxcOArcri7xu8HFvvl+e+ILymu4buusbYEVL\n"
    b"GBkYP5YMmScfKn+jnDVN4mWoN1Bq2yMhMGx6PA3hOvzPNsUoYy2BwDxNZyflzuAi\n"
    b"g59mgJm2NXtzNbSRJbMamKpQ69mzLWGdFNsRd4aH7PT7uPAURaf7B5BVp3UyjERW\n"
    b"5alSGnBqsZmvlRnVH5BDUhYsWZMPRQS9rRr4iGW0l+TH+O2VJ8aQ\n"
    b"=0Zqq\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)

# The embedded key's full fingerprint (Docker CE release signing key, rpm) --
# ownertrust is always assigned by fingerprint, never by a short id.
GPG_KEY_FINGERPRINT = "060A61C51B558A7F742B77AAC52FEB6B621E9F35"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the demo key, then walk every ownertrust level.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Every request is unprivileged: the import stages the key in the login
    user's keychain and the trust assignments write that user's trust
    database. The final ``ultimate`` repeat demonstrates idempotence: its
    apply-phase fact read sees the assignment the previous request wrote and
    reports no change.
    """
    yield op(
        gpg.import_key,
        name="Stage the demo GPG key in the login keychain",
        src=GPG_KEY,
        keyid=GPG_KEY_FINGERPRINT,
    )
    yield op(
        gpg.trust,
        name="Mark demo GPG key ownertrust unknown",
        fingerprint=GPG_KEY_FINGERPRINT,
        level="unknown",
    )
    yield op(
        gpg.trust,
        name="Mark demo GPG key ownertrust never",
        fingerprint=GPG_KEY_FINGERPRINT,
        level="never",
    )
    yield op(
        gpg.trust,
        name="Mark demo GPG key ownertrust marginal",
        fingerprint=GPG_KEY_FINGERPRINT,
        level="marginal",
    )
    yield op(
        gpg.trust,
        name="Mark demo GPG key ownertrust full",
        fingerprint=GPG_KEY_FINGERPRINT,
        level="full",
    )
    yield op(
        gpg.trust,
        name="Trust demo GPG key ultimately",
        fingerprint=GPG_KEY_FINGERPRINT,
        level="ultimate",
    )
    yield op(
        gpg.trust,
        name="Trust demo GPG key ultimately (again, idempotent)",
        fingerprint=GPG_KEY_FINGERPRINT,
        level="ultimate",
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Delete the staged demo key, which also clears its ownertrust entry.

    The delete is idempotent: an absent key reports no change, so the shared
    host is left as found even if the main run failed early.
    """
    yield op(
        gpg.delete_key,
        name="Delete the staged demo GPG key",
        keyid=GPG_KEY_FINGERPRINT,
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

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the staged demo key ==")
            try:
                await run(inventory, cleanup)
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
