# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Import a GPG key from a controller-side stream into the target keychain or keyring file.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate, so every host in
   the inventory runs the same four requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``gpg.import_key`` imports key content into the *executing user's*
keychain (unlike ``gpg.key``, which installs a standalone keyring file).
The ``src`` is the key *content* as a seekable IO-like stream on the
control machine, never a filename or URL. One request yields two
commands: a ``GpgImportUploadCommand`` transfer spools the stream into a
sha1-derived ``/tmp`` directory over scp as the login user, then a
``GpgImportCommand`` runs one ``sh -c`` that imports the spool with
``gpg --batch --yes --import`` and removes the spool directory. The request is flagged
``sudo=True`` here so the key lands in root's keychain; the transfer
stays unprivileged regardless.

Without a ``keyid`` the import is deliberately non-idempotent: the
fingerprint of a raw key stream is unknowable controller-side, so the
operation always imports and always reports a change -- the two keychain
requests below stay changed even in the apply log. Pass ``keyid=...`` to
compare against the ``GpgKeys`` fact instead and skip an already-imported
key.

``dest=...`` imports into an explicit keyring *file* instead of the
keychain (``gpg --no-default-keyring --keyring <dest> --import``): the
merge is additive -- keys already in the file stay -- and with ``keyid``
idempotence is decided against that file's ``GpgKeyrings`` entry. A private,
mode-``0700`` ``GNUPGHOME`` inside the spool directory isolates this import
from a host-level ``use-keyboxd`` setting (as on Alpine) that would otherwise
make gpg ignore ``--keyring``; the private home is removed with the spool.
The two ``dest`` requests below import the same key into
``/tmp/docker-archive-keyring.gpg`` and then repeat it: the first changes,
the second is a no-op in the apply log. ``/tmp`` is deliberate -- it keeps
the keyring-file demo applicable on every family without touching a
distribution-specific keyring directory; a real deployment would point
``dest`` at ``/etc/apt/keyrings/...`` (or ``/usr/share/keyrings/...``) on
a host that ships one. ``dest`` cannot combine with ``secret``.

**The stream below carries a real public key** -- the Docker CE release
signing key for CentOS/rpm (fingerprint
``060A61C51B558A7F742B77AAC52FEB6B621E9F35``, published at
``https://download.docker.com/linux/centos/gpg``) -- so the import
succeeds on the demo hosts. Swap in your own vendor key when deploying
elsewhere.

The stream is compared *by identity* across the prepare and apply
phases, so it is defined once at module level below -- building a fresh
stream inside the deploy generator would diverge between the phases and
raise ``DeterminismError``.

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu
one -- so plan and log show a line per host instead of a
``[skipped: when guard ...]`` one. What differs per family is the escalator:
the Alpine demo host ships no ``sudo`` binary at all, so its elevated import
commands need the driver's passwordless ``doas -n``, while the Ubuntu and
RedHat hosts elevate through ``sudo``; the deploy reads the choice from the
host's static ``family``. The unprivileged scp spool to ``/tmp`` is the same
on every host. gpg is not part of the Alpine base image, so ``main`` first
awaits ``provision_gpg`` from the sibling ``provision_gpg.py``, which
installs the family's own package (``gnupg`` via ``apt.packages``,
``gnupg2`` via ``dnf.packages``, ``gnupg`` via ``apk.packages``)
idempotently. The inventory is read from ``inventory.json`` in the current
working directory; edit it there to target your machines.

Run it with::

    uv run python examples/modules/gpg/gpg_import_key.py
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
from provision_gpg import provision_gpg

# The key content, as ONE module-level stream: OperationRequest compares the
# IO object by identity, so both phases must pass the same object (a stream
# built inside the generator would trip the determinism guard). Real armored
# bytes: the Docker CE release signing key for CentOS.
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

# The key's published fingerprint, for the idempotent dest imports below.
GPG_KEY_FINGERPRINT = "060A61C51B558A7F742B77AAC52FEB6B621E9F35"

# An explicit keyring file to import into with dest=. /tmp keeps the example
# applicable on every family in the demo inventory (no distro-specific
# keyring directory is required); a real deployment would target
# /etc/apt/keyrings or /usr/share/keyrings.
KEYRING_DEST = "/tmp/docker-archive-keyring.gpg"

def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated gpg commands need the driver's passwordless ``doas -n``, while
    the Ubuntu and RedHat hosts elevate through ``sudo``. The package that put
    ``gpg`` there in the first place is picked the same way, per family, in
    ``provision_gpg.py``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Import the key stream into root's keychain and into a keyring file.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The two keychain requests carry no ``keyid``, so both import -- gpg
    deduplicates the key material itself, but reemote cannot know that
    controller-side, so both stay changed in the apply log too. The two
    ``dest`` requests carry the key's fingerprint: the first imports into
    the keyring file, the second sees it in ``GpgKeyrings`` and is a no-op.
    Every request is elevated -- with ``doas`` on Alpine and ``sudo`` on
    the other two families, read from the host's static ``family`` above;
    the spool transfer stays unprivileged regardless.
    """
    doas = is_alpine(host)
    yield op(
        gpg.import_key,
        name="Import demo GPG key",
        src=GPG_KEY,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.import_key,
        name="Import demo GPG key (again)",
        src=GPG_KEY,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.import_key,
        name="Import demo GPG key into a keyring file",
        src=GPG_KEY,
        keyid=GPG_KEY_FINGERPRINT,
        dest=KEYRING_DEST,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.import_key,
        name="Import demo GPG key into a keyring file (again)",
        src=GPG_KEY,
        keyid=GPG_KEY_FINGERPRINT,
        dest=KEYRING_DEST,
        sudo=not doas,
        doas=doas,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install gpg on every host of the three families before anything
        # below reads or mutates gpg state, so the example runs even on the
        # Alpine host, whose base image ships no gpg (see provision_gpg.py).
        print("\n== Provisioning gpg (provision_gpg.py) ==")
        await provision_gpg(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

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