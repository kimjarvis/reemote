# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage the rpm keyring: import a GPG key from a stream, remove a legacy key.

This is a *usage* example, not part of the library. It shows reemote's
``dnf.key`` operation -- an import direction made idempotent by ``keyid``
plus an idempotent ``present=False`` removal direction -- driven end to end
over a **real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan (``--check`` stops after the plan), and the
   apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, receives the key over scp and runs the
elevated import for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit it to target your machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

The source is an **IO-like object only** -- the baseline's ``dnf.key`` takes a
``src`` that is a *filename or URL* the target host reads directly
(``rpm --import <src>``), but reemote deliberately has no controller-side
file locations, so a ``str`` ``src`` raises ``ValueError`` and the key content
must be handed over as a stream: here a module-level ``io.BytesIO``. Two rules
follow. The stream must be *seekable*: it is rewound to position 0 before it
is read. And because ``OperationRequest`` equality compares a stream
*by identity*, the deploy must pass the same object in both phases --
hence the module-level constant rather than a fresh ``BytesIO`` inside the
generator (a new object per phase would trip the determinism guard).

The ``present=True`` direction is **idempotent when ``keyid`` names the key**
(the ``gpg.import_key`` precedent, Ansible's ``rpm_key state=present``
parity): the ``RpmGpgKeys`` fact lists the imported keys, and the import is
skipped when a matching ``gpg-pubkey`` entry is already present -- so a run
against a host that already holds the key plans a no-op. The request passes
``keyid="621E9F35"``, the short id of the Docker key below (the last 8 hex
digits of its fingerprint); without ``keyid`` the direction stays stateless
(the stream's key id is unknown control-side, and rpm itself deduplicates an
already-imported key). When it does import, the one request
yields *two* commands at different privilege levels: a transfer that spools
the stream to a ``/tmp`` path over scp as the login user (transfers are never
elevated), then an elevated ``rpm --import`` of that spool file -- wrapped in
``sh -c`` so the import *and* its cleanup ``rm`` both run as root. That import
writes to the root-owned rpm keyring, so the request is flagged ``sudo=True``
and the driver elevates only the shell half, never the scp half.

The second request shows the ``present=False`` direction -- a reemote
extension beyond the baseline's import-only ``dnf.key``, mirroring Ansible's
``rpm_key state=absent`` (the step the ansible-datadog role loops over
``datadog_rpm_remove_keys`` to drop the legacy ``4172A230`` signing key).
An imported key lives in the rpm database as a ``gpg-pubkey-<keyid>-<release>``
pseudo-package, so removal names a ``keyid`` (8 hex digits, or the 16-digit
long form matched by its last 8; case-insensitive), never a stream. It IS
idempotent: the ``RpmGpgKeys`` fact lists the imported keys, and the elevated
``rpm -e gpg-pubkey-...`` is yielded only when the key is actually present --
a host without the legacy key plans a no-op. The erase is a *plain* ``sudo
rpm -e`` (a single command, no ``sh -c`` wrapper), so unlike the import it
applies cleanly even on the ``staff_t``-confined hosts below.

The script yields the import request twice to show its idempotence across the
two phases: the prepare phase plans both as changes (nothing is in the keyring
yet, so both compare against the same pre-deployment state), while the apply
phase imports on the first and reports the second as a no-op, because the
fresh per-step fact cache now sees the key the first step imported. A cleanup
pass in a ``finally`` removes the imported Docker key again
(``keyid="621E9F35"``, ``present=False``), so the hosts are left with the
keyring they started with. The legacy-key removal is left as-is: it is already
a no-op on a host without that key, and if a legacy key did pre-exist its
removal cannot be restored.

The stream embeds the real Docker Release (CE rpm) signing key -- the armored
body of ``https://download.docker.com/linux/centos/gpg`` -- so ``rpm --import``
accepts it instead of rejecting placeholder bytes; swap in your own vendor
key's armor to trust a different repository. The dry run plans regardless
(nothing is sent), and the pytest suite never touches the network. Applying
for real needs an unconfined sudo: on a RedHat host whose sudo is confined to
SELinux ``staff_t``, the elevated ``sh -c 'rpm --import ...'`` wrapper cannot
read the login user's ``0600`` scp spool (no ``CAP_DAC_OVERRIDE``), so the
import fails with ``import read failed`` until the host is relaxed (see the
``dnf`` examples page for the full caveat).

The example assumes ``dnf`` and ``rpm`` are already present on the RedHat hosts
(run the standalone ``provision_dnf.py --inventory inventory.json --present
True`` first -- an explicit no-op on RedHat); it does not provision them.
``--check`` stops after the dry plan, so no key is transferred, nothing is
imported or erased and no cleanup runs.

The requests also carry ``when=is_redhat``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``).
The predicate reads only **static** inventory data -- ``host.family``, set by
the ``"family"`` key of the inventory entry -- and is a stable module-level
function, so the prepare and apply phases reach the same skip decision. The
driver skips a rejected request without materializing it, so no key is
transferred to -- and no ``rpm`` command run on -- a host without the
binary, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The shared
inventory holds RedHat-family hosts alongside hosts in other families, so the
run visibly imports on the RedHat hosts and skips every other one.

Run it with::

    uv run python examples/modules/dnf/dnf_key.py --inventory inventory.json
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
    dnf,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The dnf provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_dnf`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_dnf import inventory_parser

# The IO-like key content, created once on the control machine: the same object
# is passed to the request in every phase, so the prepare and apply request
# sequences compare equal (OperationRequest compares it by identity). This is
# the real Docker Release (CE rpm) signing key, ASCII-armored -- the body of
# https://download.docker.com/linux/centos/gpg -- so ``rpm --import`` on the
# host accepts it instead of rejecting placeholder bytes. Replace the armor
# with your own vendor key to trust a different repository. Its fingerprint
# ends ``C52FEB6B621E9F35``, so rpm's short key id is ``621E9F35`` -- the
# ``keyid`` the import request gates on.
_DOCKER_RPM_KEY_ARMOR = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----

mQINBFit5IEBEADDt86QpYKz5flnCsOyZ/fk3WwBKxfDjwHf/GIflo+4GWAXS7wJ
1PSzPsvSDATV10J44i5WQzh99q+lZvFCVRFiNhRmlmcXG+rk1QmDh3fsCCj9Q/yP
w8jn3Hx0zDtz8PIB/18ReftYJzUo34COLiHn8WiY20uGCF2pjdPgfxE+K454c4G7
gKFqVUFYgPug2CS0quaBB5b0rpFUdzTeI5RCStd27nHCpuSDCvRYAfdv+4Y1yiVh
KKdoe3Smj+RnXeVMgDxtH9FJibZ3DK7WnMN2yeob6VqXox+FvKYJCCLkbQgQmE50
uVK0uN71A1mQDcTRKQ2q3fFGlMTqJbbzr3LwnCBE6hV0a36t+DABtZTmz5O69xdJ
WGdBeePCnWVqtDb/BdEYz7hPKskcZBarygCCe2Xi7sZieoFZuq6ltPoCsdfEdfbO
+VBVKJnExqNZCcFUTEnbH4CldWROOzMS8BGUlkGpa59Sl1t0QcmWlw1EbkeMQNrN
spdR8lobcdNS9bpAJQqSHRZh3cAM9mA3Yq/bssUS/P2quRXLjJ9mIv3dky9C3udM
+q2unvnbNpPtIUly76FJ3s8g8sHeOnmYcKqNGqHq2Q3kMdA2eIbI0MqfOIo2+Xk0
rNt3ctq3g+cQiorcN3rdHPsTRSAcp+NCz1QF9TwXYtH1XV24A6QMO0+CZwARAQAB
tCtEb2NrZXIgUmVsZWFzZSAoQ0UgcnBtKSA8ZG9ja2VyQGRvY2tlci5jb20+iQI3
BBMBCgAhBQJYrep4AhsvBQsJCAcDBRUKCQgLBRYCAwEAAh4BAheAAAoJEMUv62ti
Hp816C0P/iP+1uhSa6Qq3TIc5sIFE5JHxOO6y0R97cUdAmCbEqBiJHUPNQDQaaRG
VYBm0K013Q1gcJeUJvS32gthmIvhkstw7KTodwOM8Kl11CCqZ07NPFef1b2SaJ7l
TYpyUsT9+e343ph+O4C1oUQw6flaAJe+8ATCmI/4KxfhIjD2a/Q1voR5tUIxfexC
/LZTx05gyf2mAgEWlRm/cGTStNfqDN1uoKMlV+WFuB1j2oTUuO1/dr8mL+FgZAM3
ntWFo9gQCllNV9ahYOON2gkoZoNuPUnHsf4Bj6BQJnIXbAhMk9H2sZzwUi9bgObZ
XO8+OrP4D4B9kCAKqqaQqA+O46LzO2vhN74lm/Fy6PumHuviqDBdN+HgtRPMUuao
xnuVJSvBu9sPdgT/pR1N9u/KnfAnnLtR6g+fx4mWz+ts/riB/KRHzXd+44jGKZra
IhTMfniguMJNsyEOO0AN8Tqcl0eRBxcOArcri7xu8HFvvl+e+ILymu4buusbYEVL
GBkYP5YMmScfKn+jnDVN4mWoN1Bq2yMhMGx6PA3hOvzPNsUoYy2BwDxNZyflzuAi
g59mgJm2NXtzNbSRJbMamKpQ69mzLWGdFNsRd4aH7PT7uPAURaf7B5BVp3UyjERW
5alSGnBqsZmvlRnVH5BDUhYsWZMPRQS9rRr4iGW0l+TH+O2VJ8aQ
=0Zqq
-----END PGP PUBLIC KEY BLOCK-----
"""
GPG_KEY = io.BytesIO(_DOCKER_RPM_KEY_ARMOR.encode("ascii"))


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The rpm
    keyring import below only makes sense on a RedHat host, so the guard
    keeps it off the Alpine and Ubuntu hosts.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Import the GPG key stream -- twice -- then remove the legacy key.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_redhat`` guard each request carries, not with an ``if``.
    All three requests are idempotent on ``RpmGpgKeys``. The two import
    requests name the Docker key's short id (``keyid="621E9F35"``), so the
    first yields its two commands at different privilege levels -- an
    unprivileged scp spool of ``GPG_KEY`` to a ``/tmp`` path, then the elevated
    ``rpm --import`` of that path -- only when the key is not yet imported, and
    the second is a guaranteed no-op once the first has applied. The removal
    request yields the elevated ``rpm -e`` only when the legacy ``4172A230``
    key is in the rpm keyring. All three write to the root-owned rpm database,
    so they are flagged ``sudo=True``; the scp transfer stays unprivileged
    regardless.
    """
    yield op(
        dnf.key,
        name="Import GPG key",
        src=GPG_KEY,
        keyid="621E9F35",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.key,
        name="Re-import GPG key (no-op)",
        src=GPG_KEY,
        keyid="621E9F35",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.key,
        name="Remove legacy GPG key",
        keyid="4172A230",
        present=False,
        sudo=True,
        when=is_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the Docker GPG key this example imports.

    ``present=False`` is idempotent -- a key absent from the keyring yields no
    command -- so the cleanup leaves the hosts with the keyring they started
    with whether or not the deploy ran.
    """
    yield op(
        dnf.key,
        name="Remove imported GPG key",
        keyid="621E9F35",
        present=False,
        sudo=True,
        when=is_redhat,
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

        # --dry: prepare phase only. Nothing is transferred, imported or
        # erased, so the plan shows the import's present/absent decision (a
        # host already holding the Docker key plans a no-op) and the
        # removal's present/absent decision without
        # touching a host. A request the ``when`` guard rejects is planned as
        # [skipped: when guard is_redhat] without materializing it.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            # Each eligible host spools the key over scp, runs the elevated
            # rpm --import and removes the spool directory only when the
            # RpmGpgKeys fact reports the Docker key absent, then erases the
            # legacy key's pseudo-package if the fact reports it present.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the imported key whatever happened above -- the shared
            # hosts must come back as the sweep found them (see cleanup()). A
            # cleanup failure must not replace the run's own error: print it
            # and exit non-zero only when the run itself succeeded.
            print("\n== Cleaning up the imported GPG key ==")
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
