# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove GPG keyring files from controller-side key streams.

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

``gpg.key`` installs a GPG key as a keyring file at an explicit ``dest``
path on the target host. The ``src`` is the key *content* as a seekable
IO-like stream on the control machine, never a filename or URL (fetch a
URL on the controller and pass its bytes). One request yields two
commands at different privilege levels: a ``GpgKeyUploadCommand``
transfer spools the stream into a dest-derived ``/tmp`` directory over scp as
the login user, then a ``GpgKeyInstallCommand`` runs one elevated ``sh -c`` that
creates the destination's parent directory, dearmors the key with
``gpg --batch --yes --dearmor`` when the content is ASCII-armored (binary
content is copied verbatim), chmods the keyring ``0644`` and removes the
spool directory. The request is flagged ``sudo=True`` for the install; the
transfer stays unprivileged regardless, so the log shows a plain ``scp``
line followed by ``sudo sh -c``.

The example covers every install and removal path of the operation:

* Two installs of the same armored stream to ``/etc/apt/keyrings/reemote-demo.gpg``
  without a ``keyid``: the first installs (dearmoring the stream), the second
  is a no-op in the apply phase through the fresh per-step existence probe.
* A third install request carries the key's full fingerprint: it exercises the
  ``keyid`` idempotence branch against the destination's ``GpgKeyrings`` entry
  and is a no-op once the key is present.
* A keyring installed with ``keyid`` under
  ``/tmp/reemote-gpg-demo-keyrings/vendor.gpg``: the first request exercises the
  ``keyid`` install path from an absent keyring (dearmoring the armored
  stream), and the second is a no-op.
* Selective removal with ``present=False`` plus ``dest`` and ``keyid`` runs
  against a second staged ``/tmp`` keyring installed with the same ``keyid``:
  it deletes the Docker key by fingerprint, prunes the now-empty file, and
  repeats as a no-op.
* Selective removal with ``present=False`` plus ``keyid`` and ``working_dirs``
  scans the staged ``/tmp`` directory and prunes the keyring there; its repeat
  is a no-op.
* An armored stream installed with ``dearmor=False`` to
  ``/tmp/reemote-demo-armored.asc`` exercises the verbatim install path, and a
  whole-file ``present=False`` removal (with its no-op repeat) removes that
  file.

**The stream below carries a real public key** -- the Docker CE release
signing key for CentOS/rpm (fingerprint
``060A61C51B558A7F742B77AAC52FEB6B621E9F35``, published at
``https://download.docker.com/linux/centos/gpg``) -- so the dearmor has
valid material to convert. The keyring still lands under
``/etc/apt/keyrings/`` to demonstrate the explicit ``dest``; swap in your
own vendor key and path when deploying elsewhere.

One deployment note: ``/etc/apt/keyrings/`` is the APT-flavored keyring
directory, but the install's ``sh -c`` creates the destination's parent
itself, so the request applies on any family once elevated -- with ``sudo``
on the Ubuntu and RedHat demo hosts and the Alpine host's passwordless
``doas``. On the demo Ubuntu host docker's own keyring may already sit in that
directory (the ``apt.key`` example places it); the demo here writes a
distinct ``reemote-demo.gpg`` next to it.

The stream is compared *by identity* across the prepare and apply
phases, so it is defined once at module level below -- building a fresh
stream inside the deploy generator would diverge between the phases and
raise ``DeterminismError``.

The ``cleanup`` deploy removes the demo keyring under ``/etc/apt/keyrings/``
(elevated), the verbatim ``/tmp`` file, and the staged keyring directory
recursively; every request is idempotent, so the host is left clean even after
a partial failure.

No request carries a ``when`` guard: the deploy runs on every host the
inventory holds -- the Alpine host, both RedHat hosts and the Ubuntu hosts --
so plan and log show a line per host instead of a ``[skipped: when guard ...]``
one. What differs per family is the escalator: the Alpine demo host ships no
``sudo`` binary at all, so its elevated install/removal commands need the
driver's passwordless ``doas -n``, while the Ubuntu and RedHat hosts elevate
through ``sudo``; the deploy reads the choice from the host's static
``family``. The unprivileged scp spool to ``/tmp`` is the same on every host.

This example assumes gpg is already provisioned on every host: run the
standalone ``provision_gpg.py --inventory inventory.json --present True``
first. It does not provision gpg itself -- it only imports the shared
``inventory_parser`` utility from the helper.

Run it with::

    uv run python examples/modules/gpg/gpg_key.py --inventory inventory.json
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
    files,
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

# The key content, as ONE module-level stream: OperationRequest compares the
# IO object by identity, so both phases must pass the same object (a stream
# built inside the generator would trip the determinism guard). Real armored
# bytes: the Docker CE release signing key for CentOS/rpm.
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

# The key's full fingerprint, used for the keyid-keyed install idempotence and
# selective-removal requests.
GPG_KEY_FINGERPRINT = "060A61C51B558A7F742B77AAC52FEB6B621E9F35"

# Destinations: the elevated binary keyring under /etc, the verbatim armored
# copy under /tmp and the staged keyring directory scanned by working_dirs.
DEST = "/etc/apt/keyrings/reemote-demo.gpg"
ARMORED_DEST = "/tmp/reemote-demo-armored.asc"
KEYRING_DIR = "/tmp/reemote-gpg-demo-keyrings"
KEYRING_DEST = f"{KEYRING_DIR}/vendor.gpg"
SELECTIVE_DEST = f"{KEYRING_DIR}/selective.gpg"


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated gpg commands need the driver's passwordless ``doas -n``, while
    the Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise every install and removal path of ``gpg.key``.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Writing under ``/etc/apt/keyrings/`` needs root, so those requests are
    elevated -- with ``doas`` on Alpine and ``sudo`` on the other two
    families, read from the host's static ``family`` above; the driver
    elevates the install shell while the spool transfer rides scp as the
    login user. The ``/tmp`` keyrings are login-owned and stay unprivileged.
    """
    doas = is_alpine(host)
    yield op(
        gpg.key,
        name="Install demo GPG keyring",
        src=GPG_KEY,
        dest=DEST,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.key,
        name="Install demo GPG keyring (again)",
        src=GPG_KEY,
        dest=DEST,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.key,
        name="Ensure the demo key is in the keyring (keyid idempotence)",
        src=GPG_KEY,
        dest=DEST,
        keyid=GPG_KEY_FINGERPRINT,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        gpg.key,
        name="Install the key into a staged keyring with keyid",
        src=GPG_KEY,
        dest=KEYRING_DEST,
        keyid=GPG_KEY_FINGERPRINT,
    )
    yield op(
        gpg.key,
        name="Install the key into a staged keyring with keyid (again)",
        src=GPG_KEY,
        dest=KEYRING_DEST,
        keyid=GPG_KEY_FINGERPRINT,
    )
    yield op(
        gpg.key,
        name="Install the key into the selective-removal keyring",
        src=GPG_KEY,
        dest=SELECTIVE_DEST,
        keyid=GPG_KEY_FINGERPRINT,
    )
    yield op(
        gpg.key,
        name="Selectively remove the demo key by dest",
        dest=SELECTIVE_DEST,
        keyid=GPG_KEY_FINGERPRINT,
        present=False,
    )
    yield op(
        gpg.key,
        name="Selectively remove the demo key by dest (again)",
        dest=SELECTIVE_DEST,
        keyid=GPG_KEY_FINGERPRINT,
        present=False,
    )
    yield op(
        gpg.key,
        name="Selectively remove the demo key via working_dirs",
        keyid=GPG_KEY_FINGERPRINT,
        working_dirs=(KEYRING_DIR,),
        present=False,
    )
    yield op(
        gpg.key,
        name="Selectively remove the demo key via working_dirs (again)",
        keyid=GPG_KEY_FINGERPRINT,
        working_dirs=(KEYRING_DIR,),
        present=False,
    )
    yield op(
        gpg.key,
        name="Install the armored key verbatim",
        src=GPG_KEY,
        dest=ARMORED_DEST,
        dearmor=False,
    )
    yield op(
        gpg.key,
        name="Install the armored key verbatim (again)",
        src=GPG_KEY,
        dest=ARMORED_DEST,
        dearmor=False,
    )
    yield op(
        gpg.key,
        name="Remove the verbatim armored key file",
        dest=ARMORED_DEST,
        present=False,
    )
    yield op(
        gpg.key,
        name="Remove the verbatim armored key file (again)",
        dest=ARMORED_DEST,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example keyrings and staged directory.

    Every request is idempotent, so the shared host is left exactly as found
    even if the main run failed before removing its own artifacts.
    """
    doas = is_alpine(host)
    yield op(
        files.file,
        name="Remove the demo /etc keyring",
        path=DEST,
        present=False,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        files.file,
        name="Remove the verbatim armored key",
        path=ARMORED_DEST,
        present=False,
    )
    yield op(
        files.directory,
        name="Remove the staged keyring directory",
        path=KEYRING_DIR,
        present=False,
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
            print("\n== Cleaning up the demo keyrings ==")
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
